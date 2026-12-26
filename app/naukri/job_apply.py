"""Apply to a job, answering Naukri's chatbot / screening questions with the QA agent."""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass

from playwright.async_api import Locator, Page
from playwright.async_api import TimeoutError as PlaywrightTimeout

from app.ai.qa_agent import OPTION_TYPES, Answer, QAAgent, Question
from app.config import BrowserCfg, ProfileData, QACfg
from app.db import models as m
from app.errors import PageLoadError, PauseForHuman, SkipJob
from app.jobs import JobPosting
from app.naukri.browser import exists, find, find_all, goto, human_click, human_pause, human_type, page_has_error, set_stage
from app.notify import Notifier
from app.util import resume_payload

log = logging.getLogger(__name__)
MAX_STEPS = 20  # hard stop for runaway chatbots


@dataclass
class ApplyResult:
    status: str  # one of db.models statuses
    reason: str = ""


class JobApplier:
    def __init__(self, bc: BrowserCfg, qa_cfg: QACfg, qa: QAAgent, notifier: Notifier, headless: bool) -> None:
        self.bc, self.qa_cfg, self.qa, self.notifier, self.headless = bc, qa_cfg, qa, notifier, headless
        from app.naukri.external_apply import ExternalApplier
        self.external = ExternalApplier(bc, qa, notifier, headless, bc.manual_challenge_wait_seconds)

    async def _apply_external(self, page: Page, job: JobPosting, data: ProfileData, profile: str) -> ApplyResult:
        """Click 'Apply on company site' and fill the employer's own form."""
        from app.naukri.selectors import sel
        selector = ", ".join(sel("apply_external_button"))
        res = await self.external.apply_from_naukri(page, job, data, profile, self.resume_path, selector)
        return ApplyResult(res.status, res.reason)

    async def apply_nvite(self, page: Page, job: JobPosting, data: ProfileData, profile: str) -> ApplyResult:
        """Open /mnjuser/inbox, select this invitation, click Apply (or 'Share interest'), then run the usual
        chatbot loop (questions, resume step) and verify on the page."""
        from app.naukri.job_search import NVITES_URL
        await goto(page, NVITES_URL, self.bc)
        await exists(page, "nvite_card_live", 10000)
        target = None
        for _ in range(6):
            for card in await find_all(page, "nvite_card_live"):
                t = " ".join((await card.locator(".job-card .title").first.inner_text()).split())
                c = " ".join((await card.locator(".company-card").first.inner_text()).split())
                if t == job.title and (not job.company or c.startswith(job.company)):
                    target = card
                    break
            if target:
                break
            await page.mouse.wheel(0, 1500)
            await human_pause(self.bc, 0.5)
        if not target:
            return ApplyResult(m.FAILED, "NVite no longer in the inbox")
        await human_click(self.bc, target)
        await human_pause(self.bc, 1.5)
        btn = await find(page, "nvite_apply", 5000)
        if not btn:
            return ApplyResult(m.SKIPPED, "no Apply/Share-interest button (already applied?)")
        if re.search(r"applied", (await btn.inner_text()), re.I):
            return ApplyResult(m.SKIPPED, "already applied")
        await human_click(self.bc, btn)
        await human_pause(self.bc, 2)
        try:
            res = await self._complete(page, job, data, profile)
        except PlaywrightTimeout:
            res = ApplyResult(m.FAILED, "timed out interacting with the NVite page")
        except SkipJob as e:
            res = ApplyResult(m.SKIPPED, f"skipped: {e}")
        except PauseForHuman as e:
            res = ApplyResult(m.NEEDS_REVIEW, str(e))
        if res.status != m.APPLIED:  # verify on the page: the Apply button turns into 'Applied' / disappears
            await human_pause(self.bc, 1.5)
            b2 = await find(page, "nvite_apply", 1500)
            if b2 is None or re.search(r"applied", await b2.inner_text(), re.I):
                res = ApplyResult(m.APPLIED, f"NVite applied (verified on page; chatbot result was: {res.reason})")
        return res

    async def share_interest(self, page: Page, job: JobPosting) -> ApplyResult:
        """Early-access roles: find the card on the early-access page and click 'Share interest'."""
        from app.naukri.job_search import EARLY_ACCESS_URL
        await goto(page, EARLY_ACCESS_URL, self.bc)
        await exists(page, "early_card_live", 10000)
        for _ in range(25):
            for card in await find_all(page, "early_card_live"):
                title = " ".join((await card.locator("a.title").first.inner_text()).split())
                loc = " ".join((await card.locator(".loc-wrap").first.inner_text()).split()) if await card.locator(".loc-wrap").count() else ""
                same_loc = (not job.location or not loc or loc == job.location or loc in job.location
                            or job.location in loc or loc.split(",")[0].strip().lower() == job.location.split(",")[0].strip().lower())
                if " ".join(title.lower().split()) == " ".join(job.title.lower().split()) and same_loc:
                    btn = card.locator("button:has-text('Share interest')").first
                    if not await btn.count():
                        return ApplyResult(m.SKIPPED, "interest already shared")
                    await human_click(self.bc, btn)
                    await human_pause(self.bc, 1.5)
                    done = not await card.locator("button:has-text('Share interest')").count() or \
                        await card.locator("button.shared, :text('Interest shared')").count()
                    return ApplyResult(m.APPLIED, "early access: interest shared") if done else \
                        ApplyResult(m.FAILED, "clicked Share interest but no confirmation")
            await page.mouse.wheel(0, 2500)
            await human_pause(self.bc, 0.6)
        return ApplyResult(m.FAILED, "early-access card not found (list changed)")

    async def share_all_early(self, page: Page, blacklist: list[str] | None = None, limit: int = 10 ** 9) -> list[tuple[JobPosting, ApplyResult]]:
        """Open the early-access page ONCE, load the whole list, and click 'Share interest' on every card (except blacklisted
        companies). Returns one (job, result) per card seen; cards whose interest was already shared are returned as SKIPPED."""
        from app.naukri.job_search import EARLY_ACCESS_URL, parse_early_cards
        from app.util import norm
        black = [norm(b) for b in (blacklist or []) if b]
        await goto(page, EARLY_ACCESS_URL, self.bc)
        await exists(page, "early_card_live", 10000)
        sel_card = "div.cust-job-tuple.listing-s2j-tuple"
        count, stable = 0, 0
        for _ in range(80):  # the list is lazy-loaded: keep scrolling until no new cards appear
            await page.mouse.wheel(0, 3000)
            await human_pause(self.bc, 0.6)
            n = await page.locator(sel_card).count()
            stable = stable + 1 if n == count else 0
            count = n
            if stable >= 4:
                break
        log.info("early-access list loaded", extra={"ctx": {"cards": count}})

        async def snapshot() -> list[JobPosting | None]:
            htmls = await page.eval_on_selector_all(sel_card, "els => els.map(e => e.outerHTML)")
            out: list[JobPosting | None] = []
            for h in htmls:
                parsed = parse_early_cards(h)
                out.append(parsed[0] if parsed else None)
            return out

        results: dict[str, tuple[JobPosting, ApplyResult]] = {}
        shared = 0
        for _ in range(count * 2 + 10):  # re-read the DOM each time: sharing can re-render or remove cards
            jobs = await snapshot()
            nxt = None
            for i, j in enumerate(jobs):
                if j is None or j.job_id in results:
                    continue
                if black and j.company and any(b in norm(j.company) or norm(j.company) in b for b in black):
                    results[j.job_id] = (j, ApplyResult(m.SKIPPED, f"company blacklisted ({j.company})"))
                    continue
                btn = page.locator(sel_card).nth(i).locator("button:has-text('Share interest')").first
                if not await btn.count():
                    results[j.job_id] = (j, ApplyResult(m.SKIPPED, "interest already shared"))
                    continue
                if shared >= limit:
                    return list(results.values())
                nxt = (i, j, btn)
                break
            if nxt is None:
                break
            i, j, btn = nxt
            try:
                await human_click(self.bc, btn)
                await human_pause(self.bc, 1.0)
                card = page.locator(sel_card).nth(i)
                done = not await card.locator("button:has-text('Share interest')").count() or \
                    bool(await card.locator("button.shared, :text('Interest shared')").count())
                if not done:  # the page may have re-rendered: check by identity
                    again = await snapshot()
                    k = next((x for x, y in enumerate(again) if y and y.job_id == j.job_id), None)
                    done = k is None or not await page.locator(sel_card).nth(k).locator("button:has-text('Share interest')").count()
                results[j.job_id] = (j, ApplyResult(m.APPLIED, "early access: interest shared") if done
                                     else ApplyResult(m.FAILED, "clicked Share interest but no confirmation"))
                shared += int(done)
            except Exception as e:  # noqa: BLE001 - one stuck card must not stop the rest
                results[j.job_id] = (j, ApplyResult(m.FAILED, f"share interest failed: {type(e).__name__}"))
        return list(results.values())

    async def apply(self, page: Page, job: JobPosting, data: ProfileData, profile: str, resume_path: str = "", allow_external: bool = True,
                    exclude_companies: list[str] | None = None) -> ApplyResult:
        self.resume_path, self.person_name = resume_path, data.name
        self.exclude_companies = exclude_companies or []
        if job.source == "early_access":
            return await self.share_interest(page, job)
        if job.source == "nvite":
            return await self.apply_nvite(page, job, data, profile)
        set_stage(f"apply:open {job.title[:40]}")
        try:
            await goto(page, job.url, self.bc, alt_urls=(job.raw_url,))
        except PageLoadError as e:  # leave it queued so the next run retries with a fresh page
            return ApplyResult(m.QUEUED, f"page error, will retry: {e}")

        if await exists(page, "already_applied", 1500):
            return ApplyResult(m.SKIPPED, "already applied")
        if not await exists(page, "apply_button", 3000):
            ext_btn = await find(page, "apply_external_button", 500)
            if ext_btn:
                if not allow_external:
                    return ApplyResult(m.EXTERNAL, "apply on company site (disabled)")
                if any(re.search(rf"\b{re.escape(c)}\b", job.company or "", re.I) for c in self.exclude_companies):
                    return ApplyResult(m.EXTERNAL, f"company-site apply skipped: {job.company} is excluded")
                return await self._apply_external(page, job, data, profile)
            return ApplyResult(m.FAILED, "apply button not found")

        btn = await find(page, "apply_button", 1000)
        assert btn is not None
        await human_click(self.bc, btn)
        await human_pause(self.bc, 1.5)

        try:
            res = await self._complete(page, job, data, profile)
        except PlaywrightTimeout as e:
            res = ApplyResult(m.FAILED, f"timed out interacting with the page: {str(e).splitlines()[0][:120]}")
        except SkipJob as e:
            res = ApplyResult(m.SKIPPED, f"skipped: {e}")
        except PauseForHuman as e:
            res = ApplyResult(m.NEEDS_REVIEW, str(e))
        return await self._verify(page, job, res)

    async def _verify(self, page: Page, job: JobPosting, res: ApplyResult) -> ApplyResult:
        """Ground truth beats banners: if the job page now shows the 'Applied' label, the application went through
        (e.g. after the 'I'll do it later' resume fallback there is no success banner)."""
        if res.status == m.APPLIED:
            return res
        try:
            await goto(page, job.url, self.bc, alt_urls=(job.raw_url,))
            if await exists(page, "already_applied", 3000):
                return ApplyResult(m.APPLIED, f"applied (verified on page; chatbot result was: {res.reason})")
        except Exception as e:  # noqa: BLE001 - verification is best-effort
            log.warning("could not verify application state: %s", type(e).__name__)
        return res

    # ---- chatbot loop ------------------------------------------------------- #
    async def _complete(self, page: Page, job: JobPosting, data: ProfileData, profile: str) -> ApplyResult:
        last_q, repeats, recoveries = "", 0, 0
        for _ in range(MAX_STEPS):
            set_stage("apply:chatbot")
            if await page_has_error(page):  # error screen mid-application: reload the posting and start the apply again
                recoveries += 1
                log.warning("error screen during apply; recovering (%d/3)", recoveries, extra={"ctx": {"job": job.title}})
                if recoveries > 3:
                    return ApplyResult(m.QUEUED, "error screen kept appearing; will retry on a later run")
                await goto(page, job.url, self.bc, alt_urls=(job.raw_url,))
                if await exists(page, "already_applied", 2500):
                    return ApplyResult(m.APPLIED, "applied (verified after error screen)")
                btn = await find(page, "apply_button", 4000)
                if btn:
                    await human_click(self.bc, btn)
                    await human_pause(self.bc, 1.5)
                continue
            if await exists(page, "apply_success", 1500):
                return ApplyResult(m.APPLIED, "applied")
            if not await exists(page, "chatbot_container", 2500):
                # no chatbot: one-click apply may have finished without a visible banner
                await human_pause(self.bc)
                return (ApplyResult(m.APPLIED, "applied (no questions)") if await exists(page, "apply_success", 3000)
                        else ApplyResult(m.FAILED, "no confirmation after clicking apply"))

            # "Please upload your resume / Upload Resume / I'll do it later" can appear as a popup outside the
            # chatbot drawer too: try the local file, else "I'll do it later", then carry on applying.
            if await find(page, "chatbot_later_chip", 0):
                if await self._resume_step(page, Question("Please upload your resume")):
                    await human_pause(self.bc, 1.2)
                    continue
            q = await self._read_question(page)
            if q is None:
                await asyncio.sleep(1.2)
                continue
            repeats = repeats + 1 if q.text == last_q else 0
            last_q = q.text
            if repeats >= 3:
                return ApplyResult(m.FAILED, f"stuck on question: {q.text[:80]}")

            if await self._resume_step(page, q):
                await human_pause(self.bc, 1.2)
                continue
            ans = await self.qa.answer(profile, data, q, job)
            if ans.action == "skip_job":
                raise SkipJob(f"cannot answer: {q.text[:100]}")
            if ans.action == "pause":
                await self._pause(page, job, q)
                continue  # headed: human answered; loop continues
            await self._fill(page, q, ans)
            await human_pause(self.bc, 1.2)
        return ApplyResult(m.FAILED, "chatbot exceeded max steps")

    async def _resume_step(self, page: Page, q: Question) -> bool:
        """'Please upload your resume' step. Order of attempts:
        1. upload the local resume file (profile.resume_path) via the chatbot's file input;
        2. if Naukri rejects it / Save stays disabled, click "I'll do it later" so the resume ALREADY on the
           Naukri profile is used. Returns True when this step was handled (so the caller moves on)."""
        import re
        from pathlib import Path
        if not re.search(r"(upload|attach|share).{0,20}(resume|cv)|(resume|cv).{0,20}upload", q.text, re.I):
            return False

        path = Path(self.resume_path).expanduser().resolve() if self.resume_path else None
        fi = await find(page, "chatbot_file_input", 1500, visible=False)
        if fi and path and path.is_file():
            await fi.set_input_files(resume_payload(str(path), self.person_name))
            log.info("chatbot: uploading local resume", extra={"ctx": {"file": path.name}})
            # Wait up to ~12s for Naukri's verdict: Save becomes enabled = accepted, error text = rejected.
            for _ in range(24):
                if await find(page, "chatbot_send_enabled", 0):
                    await self._click_send(page)
                    log.info("chatbot: local resume accepted")
                    return True
                if await find(page, "chatbot_upload_error", 0):
                    break
                await asyncio.sleep(0.5)
            log.warning("chatbot: local resume upload not accepted; falling back to the resume on the Naukri profile")
        else:
            log.warning("chatbot: no local resume file / upload input; using the resume on the Naukri profile")

        later = await find(page, "chatbot_later_chip", 4000)
        if later:
            await human_click(self.bc, later)
            log.info("chatbot: chose \"I'll do it later\" (Naukri profile resume is used)")
            return True
        return False  # nothing we can do here; QA policy decides (default skip_job)

    async def _click_send(self, page: Page, wait_s: float = 6.0) -> bool:
        """Click Save/Send once it is enabled (the control is disabled until the step is valid)."""
        btn = await find(page, "chatbot_send_enabled", int(wait_s * 1000))
        if not btn:
            return False
        await human_click(self.bc, btn)
        return True

    async def _pause(self, page: Page, job: JobPosting, q: Question) -> None:
        await self.notifier.notify("qa_pause", f"Question needs you: {job.title} @ {job.company}",
                                   f"{q.text}\nOptions: {q.options}\n{job.url}")
        if self.headless or self.qa_cfg.wait_for_manual_seconds <= 0:
            raise PauseForHuman(f"unanswered question: {q.text[:100]}")
        log.warning("waiting up to %ss for you to answer manually", self.qa_cfg.wait_for_manual_seconds)
        if not await exists(page, "apply_success", self.qa_cfg.wait_for_manual_seconds * 1000):
            raise PauseForHuman(f"no manual answer given: {q.text[:100]}")

    async def _read_question(self, page: Page) -> Question | None:
        msgs = await find_all(page, "chatbot_bot_message")
        if not msgs:
            return None
        text = " ".join((await msgs[-1].inner_text()).split())
        if not text:
            return None

        radios = [" ".join((await o.inner_text()).split()) for o in await find_all(page, "chatbot_radio_option")]
        chips = [" ".join((await o.inner_text()).split()) for o in await find_all(page, "chatbot_chip")]
        checks = [" ".join((await o.inner_text()).split()) for o in await find_all(page, "chatbot_checkbox")]
        # Naukri adds a "Skip this question" chip to free-text steps; it is not an answer option. Drop it so a typed
        # question (CTC, notice period, PAN...) is read as text, not as a radio with one useless option.
        def _real(opts: list[str]) -> list[str]:
            return [o for o in opts if o and not re.fullmatch(r"skip( this question)?", o.strip(), re.I)]
        checks, radios, chips = _real(checks), _real(radios), _real(chips)
        if checks:
            return Question(text, "checkbox", checks)
        if radios or chips:
            return Question(text, "radio", radios or chips)

        sel_el = await find(page, "chatbot_select", 300)
        if sel_el and await sel_el.evaluate("e => e.tagName") == "SELECT":
            opts = [o.strip() for o in await sel_el.locator("option").all_inner_texts() if o.strip()]
            return Question(text, "dropdown", opts)

        box = await find(page, "chatbot_text_input", 500)
        if not box:
            return None
        kind = await box.evaluate("e => (e.type || e.tagName || '').toLowerCase()")
        return Question(text, "number" if kind == "number" else "textarea" if kind == "textarea" else "text")

    async def _fill(self, page: Page, q: Question, ans: Answer) -> None:
        value = ans.value or ""
        if q.input_type in OPTION_TYPES:
            wanted = value.split("||") if q.input_type == "checkbox" else [value]
            key = ("chatbot_checkbox" if q.input_type == "checkbox"
                   else "chatbot_radio_option" if await find_all(page, "chatbot_radio_option") else "chatbot_chip")
            if q.input_type == "dropdown":
                el = await find(page, "chatbot_select", 500)
                if el:
                    await el.select_option(label=value)
            else:
                for opt in await find_all(page, key):
                    if " ".join((await opt.inner_text()).split()) in wanted:
                        await human_click(self.bc, opt)
        else:
            box = await find(page, "chatbot_text_input", 2000)
            if not box:
                raise SkipJob("input box vanished")
            await self._type_into(box, value)
        if not await self._click_send(page, 6.0):
            # some steps (radio/chips) submit on click and have no Save; only complain for typed answers
            if q.input_type not in OPTION_TYPES:
                raise SkipJob("Save button never became enabled (answer rejected?)")

    async def _type_into(self, box: Locator, value: str) -> None:
        editable = await box.evaluate("e => e.isContentEditable")
        if editable:  # contenteditable divs don't support fill()
            await box.click()
            await box.press("Control+A")
            await box.press("Delete")
            await box.press_sequentially(value, delay=60)
        else:
            await human_type(self.bc, box, value)
