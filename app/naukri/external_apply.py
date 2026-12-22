"""'Apply on company site': follow the link to the employer's own application form and fill it from profile data.

Best-effort generic form filler (works well for single/multi-step forms like Greenhouse, Lever, Ashby, SmartRecruiters,
Zoho Recruit, custom career pages). It deliberately STOPS (status needs_review, job URL logged + notification) when:
  * the site requires an account / login / password and offers no 'Continue with Google' (it never creates
    password accounts; with Google SSO it signs in using the Google account already logged in to this browser),
  * a CAPTCHA appears (headed mode: waits for you to solve it),
  * a required field cannot be answered truthfully from your profile data or the LLM,
  * no success confirmation is seen (it never claims "applied" without one).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from playwright.async_api import Page

from app.ai.qa_agent import QAAgent, Question
from app.config import BrowserCfg, ProfileData
from app.db import models as m
from app.jobs import JobPosting
from app.notify import Notifier
from app.util import resume_payload

log = logging.getLogger(__name__)
MAX_STEPS = 8

SUCCESS_RX = re.compile(r"thank you for (applying|your (application|interest))|application (has been |was )?(submitted|received|sent)|"
                        r"successfully (applied|submitted)|we('| ha)ve received your application|you('| ha)ve applied", re.I)
SUBMIT_RX = re.compile(r"^\s*(submit( application)?|apply( now| for this job)?|send application|finish|complete application|"
                       r"next|continue|save and continue|review( application)?)\s*$", re.I)
CONSENT_RX = re.compile(r"agree|consent|terms|privacy|acknowledge|certify|confirm that|i have read|gdpr|data processing", re.I)

# JS: collect every visible form control with a best-effort human label. Elements get data-ag ids to re-find them.
EXTRACT_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden';
  const clean = s => (s || '').replace(/\s+/g, ' ').replace(/\*/g, '').trim();
  const labelOf = e => {
    if (e.labels && e.labels.length) return clean(e.labels[0].innerText);
    const al = e.getAttribute('aria-label'); if (al) return clean(al);
    const lb = e.getAttribute('aria-labelledby');
    if (lb) { const t = lb.split(' ').map(i => document.getElementById(i)?.innerText || '').join(' '); if (clean(t)) return clean(t); }
    const wrap = e.closest('label'); if (wrap) return clean(wrap.innerText);
    let p = e.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
      const l = p.querySelector('label, legend, [class*=label], [class*=question]');
      if (l && l.innerText && !l.contains(e) ) return clean(l.innerText);
    }
    return clean(e.placeholder || e.name || e.id);
  };
  const groupLabel = e => {
    const fs = e.closest('fieldset'); const lg = fs && fs.querySelector('legend'); if (lg) return clean(lg.innerText);
    let p = e.parentElement;
    for (let i = 0; i < 5 && p; i++, p = p.parentElement) {
      const l = p.querySelector('legend, [class*=question], [class*=label], label:not([for])');
      if (l && !l.contains(e) && clean(l.innerText).length > 2) return clean(l.innerText);
    }
    return clean(e.name);
  };
  const out = [], seenGroups = {}; let n = 0;
  document.querySelectorAll('input, textarea, select').forEach(e => {
    const type = (e.type || e.tagName).toLowerCase();
    if (['hidden','submit','button','image','reset'].includes(type) || e.disabled) return;
    if (type !== 'file' && !vis(e)) return;
    const id = String(++n); e.setAttribute('data-ag', id);
    const base = {id, tag: e.tagName.toLowerCase(), type, required: e.required || e.getAttribute('aria-required') === 'true',
                  value: e.value || '', name: e.name || ''};
    if (type === 'radio' || type === 'checkbox') {
      const key = type + ':' + (e.name || groupLabel(e));
      const opt = {id, label: labelOf(e), checked: e.checked};
      if (type === 'radio' || (e.name && document.querySelectorAll('input[type=checkbox][name="'+CSS.escape(e.name)+'"]').length > 1)) {
        if (seenGroups[key]) { seenGroups[key].options.push(opt); return; }
        const g = {...base, label: groupLabel(e), options: [opt], group: true}; seenGroups[key] = g; out.push(g); return;
      }
      out.push({...base, label: labelOf(e), options: [opt], group: false}); return;
    }
    const f = {...base, label: labelOf(e), options: []};
    if (e.tagName === 'SELECT') f.options = [...e.options].map(o => clean(o.text)).filter(t => t && !/^(select|choose|please)/i.test(t));
    out.push(f);
  });
  return out;
}
"""


@dataclass
class ExternalResult:
    status: str
    reason: str
    url: str = ""


class ExternalApplier:
    def __init__(self, bc: BrowserCfg, qa: QAAgent, notifier: Notifier, headless: bool, challenge_wait: int = 300) -> None:
        self.bc, self.qa, self.notifier, self.headless, self.challenge_wait = bc, qa, notifier, headless, challenge_wait

    # ---- entry: called on the Naukri job page ---------------------------------------------- #
    async def apply_from_naukri(self, page: Page, job: JobPosting, data: ProfileData, profile: str,
                                resume_path: str, button_selector: str) -> ExternalResult:
        ctx = page.context
        before = set(ctx.pages)
        try:
            async with ctx.expect_page(timeout=9000) as pi:
                await page.locator(button_selector).first.click()
            ext = await pi.value
        except Exception:  # noqa: BLE001 - same-tab navigation (no popup)
            await page.wait_for_timeout(2500)
            new = [p for p in ctx.pages if p not in before]
            ext = new[0] if new else page
        try:
            await ext.wait_for_load_state("domcontentloaded", timeout=30000)
            await ext.wait_for_timeout(2500)
            res = await self.fill_and_submit(ext, job, data, profile, resume_path)
        finally:
            if ext is not page:
                await ext.close()
        return res

    # ---- generic form flow (also used directly in tests) ------------------------------------- #
    async def fill_and_submit(self, page: Page, job: JobPosting, data: ProfileData, profile: str,
                              resume_path: str) -> ExternalResult:
        url = page.url
        tried_google = False
        self._active = page
        for step in range(1, MAX_STEPS + 1):
            url = page.url
            if await self._success(page):
                return ExternalResult(m.APPLIED, f"company site: submitted ({step - 1} step(s))", url)
            fields = await page.evaluate(EXTRACT_JS)
            # Login wall (password box, or no fillable fields) + a Google button -> sign in with Google, then carry on.
            if not tried_google and (not fields or await page.locator("input[type='password']:visible").count()):
                btn = await self._google_button(page)
                if btn is not None:
                    tried_google = True
                    err = await self._google_sso(page, btn, data)
                    if err:
                        return await self._needs_review(job, page.url, err)
                    page = self._active
                    continue
            if (stop := await self._blocker(page)):
                return await self._needs_review(job, url, stop)

            if not fields:  # landing page: click an Apply link/button to reach the form
                if await self._click_apply_entry(page):
                    await page.wait_for_timeout(3000)
                    continue
                return await self._needs_review(job, url, "no application form found on the company page")

            missing = await self._fill_fields(page, fields, job, data, profile, resume_path)
            if missing:
                return await self._needs_review(job, url, "could not answer required field(s): " + "; ".join(missing[:5]))

            if not await self._click_submit(page):
                return await self._needs_review(job, url, "no submit/next button found")
            await page.wait_for_timeout(4000)

        return await self._needs_review(job, page.url, "form needed more than %d steps" % MAX_STEPS)

    # ---- pieces ---------------------------------------------------------------------------- #
    async def _success(self, page: Page) -> bool:
        try:
            return bool(SUCCESS_RX.search((await page.inner_text("body", timeout=3000))[:6000]))
        except Exception:  # noqa: BLE001
            return False

    async def _blocker(self, page: Page) -> str:
        """Reasons we must not continue unattended (account wall / CAPTCHA)."""
        captcha = await page.locator("iframe[src*='recaptcha'], iframe[src*='hcaptcha'], .g-recaptcha, .h-captcha, "
                                     "[class*='captcha' i]:visible").count()
        if captcha:
            if self.headless:
                return "CAPTCHA on the company site (needs a human)"
            log.warning("CAPTCHA on company site; waiting up to %ss for you to solve it", self.challenge_wait)
            try:
                await page.wait_for_selector("iframe[src*='recaptcha'], iframe[src*='hcaptcha'], .g-recaptcha, .h-captcha",
                                             state="detached", timeout=self.challenge_wait * 1000)
            except Exception:  # noqa: BLE001
                return "CAPTCHA not solved in time"
        pw = await page.locator("input[type='password']:visible").count()
        if pw:
            return "company site requires an account / login (agent does not create accounts)"
        return ""

    # ---- Google sign-in ("Continue with Google") ------------------------------------------- #
    GOOGLE_RX = re.compile(r"(sign|log)[\s-]*(in|up)\s+with\s+google|continue\s+with\s+google|use\s+(my\s+)?google|^\s*google\s*$", re.I)

    async def _google_button(self, page: Page):
        for role in ("button", "link"):
            loc = page.get_by_role(role, name=self.GOOGLE_RX)
            if await loc.count():
                return loc.first
        alt = page.locator("[aria-label*='Google' i]:visible, [data-provider='google']:visible, a[href*='accounts.google.com']:visible, "
                           "button:has-text('Google'):visible").first
        return alt if await alt.count() else None

    async def _google_sso(self, page: Page, btn, data: ProfileData) -> str:
        """Click 'Continue with Google' and pick the profile's Google account. Returns '' on success, else the reason.
        It NEVER types a Google password: the Google account must already be signed in in this browser (log in to Google
        once in the headed browser; the session is saved with the Naukri cookies). If Google asks for a password / 2-step
        verification, headed mode waits for you to finish it; headless gives up and flags the job for review."""
        email = (data.email or "").lower()
        ctx = page.context
        before = set(ctx.pages)
        try:
            async with ctx.expect_page(timeout=6000) as pi:
                await btn.click(timeout=8000)
            gp = await pi.value
        except Exception:  # noqa: BLE001 - same-tab redirect to Google
            await page.wait_for_timeout(2500)
            new = [p for p in ctx.pages if p not in before]
            gp = new[0] if new else page
        try:
            await gp.wait_for_load_state("domcontentloaded", timeout=20000)
            await gp.wait_for_timeout(2000)
            for _ in range(6):
                if "google.com" not in gp.url:
                    break
                # account chooser: click the tile for this profile's email
                tile = gp.locator(f"[data-identifier='{email}' i], [data-email='{email}' i]").first if email else None
                if tile is not None and await tile.count():
                    await tile.click(timeout=6000)
                    await gp.wait_for_timeout(2500)
                    continue
                # consent / continue screens
                cont = gp.get_by_role("button", name=re.compile(r"^\s*(continue|allow|next|confirm|yes)\s*$", re.I))
                if await cont.count() and not await gp.locator("input[type='password']:visible, input[type='email']:visible").count():
                    await cont.first.click(timeout=6000)
                    await gp.wait_for_timeout(2500)
                    continue
                # needs a password / 2FA / new login: only a human can do that
                if await gp.locator("input[type='password']:visible, input[type='email']:visible, #totpPname, #challenge").count():
                    if self.headless:
                        return "Google needs you to sign in first (log in to Google once in the headed browser)"
                    log.warning("Google sign-in needs you (password / 2-step); waiting up to %ss", self.challenge_wait)
                    try:
                        await gp.wait_for_url(lambda u: "google.com" not in u, timeout=self.challenge_wait * 1000)
                    except Exception:  # noqa: BLE001
                        return "Google sign-in was not completed in time"
                    break
                await gp.wait_for_timeout(2000)
            else:
                return "could not get through the Google account chooser"
        except Exception as e:  # noqa: BLE001
            return f"Google sign-in failed: {type(e).__name__}"
        # popup flow: the popup closes and the original page continues; redirect flow: gp is the page itself
        if gp is not page and not gp.is_closed():
            try:
                await gp.wait_for_event("close", timeout=15000)
            except Exception:  # noqa: BLE001
                pass
        self._active = gp if (gp is page) else page
        await self._active.wait_for_timeout(3500)
        return ""

    async def _click_apply_entry(self, page: Page) -> bool:
        for loc in (page.get_by_role("link", name=re.compile(r"^\s*apply( now| for this job| here)?\s*$", re.I)),
                    page.get_by_role("button", name=re.compile(r"^\s*apply( now| for this job| here)?\s*$", re.I))):
            if await loc.count():
                try:
                    await loc.first.click(timeout=5000)
                    return True
                except Exception:  # noqa: BLE001
                    continue
        return False

    async def _click_submit(self, page: Page) -> bool:
        cands = page.locator("button:visible, input[type='submit']:visible, a[role='button']:visible")
        n = await cands.count()
        best = None
        for i in range(min(n, 40)):
            el = cands.nth(i)
            txt = (await el.inner_text()).strip() if await el.evaluate("e => e.tagName") != "INPUT" else (await el.get_attribute("value") or "")
            if SUBMIT_RX.match(txt):
                final = re.match(r"^\s*(submit|send application|finish|complete)", txt, re.I)
                if final:  # a final-submit button always wins over 'next'
                    best = el
                    break
                best = best or el
        if best is None:
            return False
        await best.scroll_into_view_if_needed()
        await best.click(timeout=8000)
        return True

    async def _fill_fields(self, page: Page, fields: list[dict], job: JobPosting, data: ProfileData, profile: str,
                           resume_path: str) -> list[str]:
        """Fill what we can; return labels of REQUIRED fields we could not answer."""
        missing: list[str] = []
        for f in fields:
            loc = page.locator(f'[data-ag="{f["id"]}"]').first
            label, typ = (f.get("label") or f.get("name") or "").strip(), f["type"]
            try:
                if typ == "file":
                    if re.search(r"cover", label, re.I) and not f["required"]:
                        continue
                    if resume_path and Path(resume_path).exists():
                        await loc.set_input_files(resume_payload(resume_path, data.name))
                    elif f["required"]:
                        missing.append(f"{label} (no resume file)")
                    continue
                if typ == "checkbox" and not f.get("group"):
                    if CONSENT_RX.search(label) and not f["options"][0]["checked"]:
                        await loc.check()
                    elif f["required"] and not f["options"][0]["checked"]:
                        missing.append(label)
                    continue
                if typ in ("text", "email", "tel", "url", "number", "textarea", "search") and f.get("value", "").strip():
                    continue  # prefilled (e.g. by the site)

                itype = {"radio": "radio", "checkbox": "checkbox", "select": "dropdown", "textarea": "textarea",
                         "number": "number"}.get(typ, "text")
                if f["tag"] == "select":
                    itype = "dropdown"
                opts = [o["label"] for o in f["options"]] if f["tag"] != "select" else f["options"]
                if not label:
                    continue
                ans = await self.qa.answer(profile, data, Question(label, itype, opts), job)
                if ans.action != "answer" or not ans.value:
                    if f["required"]:
                        missing.append(label)
                    continue
                await self._apply_answer(page, loc, f, itype, ans.value)
            except Exception as e:  # noqa: BLE001 - one odd widget must not abort the form
                log.warning("external field '%s' failed: %s", label[:60], type(e).__name__)
                if f["required"]:
                    missing.append(label)
        return missing

    async def _apply_answer(self, page: Page, loc, f: dict, itype: str, value: str) -> None:
        if f["tag"] == "select":
            await loc.select_option(label=value)
        elif itype in ("radio", "checkbox"):
            wanted = value.split("||")
            for o in f["options"]:
                if o["label"] in wanted:
                    await page.locator(f'[data-ag="{o["id"]}"]').first.check(force=True)
        else:
            await loc.fill(value)

    async def _needs_review(self, job: JobPosting, url: str, why: str) -> ExternalResult:
        log.warning("company-site application needs you: %s", why, extra={"ctx": {"job": job.title, "url": url}})
        await self.notifier.notify("qa_pause", f"Finish manually: {job.title} @ {job.company}", f"{why}\n{url}")
        return ExternalResult(m.NEEDS_REVIEW, f"{why} | {url}", url)
