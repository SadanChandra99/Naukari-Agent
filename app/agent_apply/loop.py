"""AgentApplyLoop: observe -> ask the LLM -> validate -> act -> observe again, until the application is CONFIRMED or a hard stop is reached.

Terminal statuses reuse ExternalResult (applied | needs_review | skipped | failed). Returns None only when the agent could not even start
(no usable LLM / budget used up before the first call), so the caller can silently use the rules engine instead.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from playwright.async_api import Page

from app.agent_apply import guards
from app.agent_apply.actions import Action, ActionError, Executor, Terminate, parse_actions
from app.agent_apply.observer import observe, render, visible_has
from app.agent_apply.playbook import Playbook
from app.agent_apply.prompts import SYSTEM, facts_block, step_prompt
from app.ai.provider import extract_json, purpose
from app.config import AgentApplyCfg, ProfileData
from app.db import models as m
from app.errors import LLMError, LLMUnavailable
from app.jobs import JobPosting
from app.linkedin.proof import save_proof
from app.logging_setup import redact
from app.naukri.external_apply import ExternalApplier, ExternalResult
from app.naukri.site_accounts import site_key

log = logging.getLogger(__name__)
GIVE_UP_AFTER_SAME_PAGE = 5  # rounds on an identical snapshot before the agent stops (a different approach is forced at 3)


class AgentUnavailable(Exception):
    """No LLM could be used (none configured, daily budget used up, provider down)."""


class AgentApplyLoop:
    def __init__(self, applier: ExternalApplier, cfg: AgentApplyCfg, job: JobPosting, data: ProfileData, profile: str, resume_path: str) -> None:
        self.a, self.cfg, self.job, self.data, self.profile, self.resume = applier, cfg, job, data, profile, resume_path
        self.llm = applier.qa.llm
        self.calls = 0
        self.otp_tries = 0
        self.history: list[str] = []
        self.feedback = ""
        self.folder: Path | None = applier.opts.folder
        self.transcript: Path | None = None

    # ---- logging / transcript ------------------------------------------------------------- #
    def _say(self, msg: str, **ctx: object) -> None:
        log.info("agent step: %s", msg, extra={"ctx": {"job": f"{self.job.title} @ {self.job.company}", **ctx}})

    def _record(self, **row: object) -> None:
        if self.transcript is None:
            return
        try:
            self.transcript.parent.mkdir(parents=True, exist_ok=True)
            with self.transcript.open("a", encoding="utf-8") as fh:
                fh.write(redact(json.dumps({"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **row}, default=str)) + "\n")
        except OSError:
            pass

    # ---- the LLM --------------------------------------------------------------------------- #
    async def _ask(self, prompt: str) -> dict:
        """One reply as a dict. A badly-formed reply is asked for once more. Raises AgentUnavailable when the LLM is not usable."""
        system = SYSTEM + ("\n\nSTANDING POLICY OF THE OWNER:\n" + self.a.qa.context if self.a.qa.context else "")
        for attempt in (1, 2):
            if self.calls >= self.cfg.max_llm_calls_per_job:
                raise ActionError("limit")  # handled by the caller
            self.calls += 1
            try:
                with purpose("agent"):  # the Claude budget keeps a share back for matching and screening
                    text = await asyncio.wait_for(self.llm.complete(system, prompt, json_mode=True, max_tokens=900), self.cfg.step_timeout_seconds * 2)
            except LLMUnavailable as e:
                raise AgentUnavailable(str(e)) from e
            except (LLMError, asyncio.TimeoutError) as e:
                if attempt == 2:
                    raise AgentUnavailable(f"{type(e).__name__}: {e}") from e
                continue
            try:
                return extract_json(text)
            except LLMError:
                prompt += "\n\nYour last reply was not a single JSON object. Reply with ONE JSON object only."
        raise ActionError("the model did not return valid JSON")

    # ---- results --------------------------------------------------------------------------- #
    async def _review(self, page: Page, why: str, retryable: bool = False) -> ExternalResult:
        return await self.a._needs_review(self.job, page.url, f"{why} (AI agent)" if "AI agent" not in why else why, retryable)

    async def _applied(self, page: Page, ex: Executor, how: str, steps: int) -> ExternalResult:
        proof = ""
        if not self.a.qa.is_linkedin(self.job):  # the LinkedIn path saves its own proof of the final page
            proof = await save_proof(page, self.folder / "agent_apply" / "proof" if self.folder else None, self.job.job_id)
        Playbook(self.folder).record(site_key(ex.start_url), ex.steps, ex.entry_clicks, ex.typed_labels)
        self._say("Submitted - confirmation seen", url=page.url[:80])
        return ExternalResult(m.APPLIED, f"company site: submitted by the AI agent ({how}, {steps} step(s), {self.calls} LLM call(s))"
                              + (f" | {proof}" if proof else ""), page.url)

    async def _finish(self, act: Action, page: Page, ex: Executor, start_url: str, steps: int) -> ExternalResult | None:
        status, why, evidence = act.args["status"], act.args["reason"], act.args["evidence"]
        if status == "applied":
            if await self.a._success(page, start_url):
                return await self._applied(page, ex, "confirmation text", steps)
            try:
                body = await page.inner_text("body", timeout=3000)
            except Exception:  # noqa: BLE001
                body = ""
            if visible_has(body, evidence) and not await ex.missing_required():
                return await self._applied(page, ex, "confirmation quoted by the agent", steps)
            self.feedback = ("finish 'applied' was REJECTED: no confirmation of submission is visible on this page"
                             + (" (your 'evidence' text is not on the page)" if evidence else " (no 'evidence' given)")
                             + ". Continue until the page itself says the application was received, or finish with needs_review.")
            return None
        if status == "skipped":
            return ExternalResult(m.SKIPPED, f"company site (AI agent): {why or 'skipped'}", page.url)
        if status == "failed":
            return ExternalResult(m.FAILED, f"company site (AI agent): {why or 'failed'}", page.url)
        return await self._review(page, why or "the agent needs a person to continue")

    # ---- account follow-ups ---------------------------------------------------------------- #
    async def _account_followup(self, page: Page, ex: Executor) -> None:
        """After a page change: 'account already exists' after a sign-up we just made means the generated password is not the real one."""
        o = self.a.opts
        if o.accounts is None:
            return
        try:
            body = (await page.inner_text("body", timeout=2000))[:3000]
        except Exception:  # noqa: BLE001
            return
        from app.naukri.external_apply import ALREADY_EXISTS_RX
        key = site_key(page.url)
        if not ALREADY_EXISTS_RX.search(body):
            return
        if key in ex.fresh:
            o.accounts.forget(page.url)
            ex.fresh.discard(key)
            self.feedback += ("\nTHE SITE SAYS AN ACCOUNT ALREADY EXISTS for this email and we do not know its password (the generated one was discarded). "
                              "Use the site's 'Forgot password' link with {{EMAIL}}; the reset mail goes to the same inbox. Then set a new password with "
                              "{{NEW_PASSWORD}}. If that is not possible, finish with needs_review.")
        else:
            self.feedback += "\nTHE SITE SAYS AN ACCOUNT ALREADY EXISTS: sign in with {{EMAIL}} and {{PASSWORD}} instead of registering."

    # ---- main loop ------------------------------------------------------------------------- #
    async def run(self, page: Page) -> ExternalResult | None:
        a, cfg = self.a, self.cfg
        a._active, a._pw, a._account_email = page, "", self.data.email
        a._resume_for_chooser = self.resume
        start_url = page.url
        host = site_key(start_url)
        ex = Executor(a, cfg, self.job, self.data, self.profile, self.resume, start_url)
        if cfg.transcripts and self.folder:
            self.transcript = self.folder / "agent_apply" / "transcripts" / (re.sub(r"[^A-Za-z0-9_-]+", "_", self.job.job_id)[:80] + ".jsonl")
        if cfg.vision:
            log.info("agent_apply.vision is on, but the current LLM providers are text-only: screenshots are not sent")
        known = Playbook(self.folder).load(host)
        share = a.qa.cfg.share_contact_with_llm
        facts = facts_block(self.data, share)
        masks = () if share else ((self.data.email, "{{EMAIL}}"), (self.data.phone, "{{PHONE}}"))  # the page may show the candidate's own contact details
        accounts = ("a stored account exists for this site: sign in with {{EMAIL}} / {{PASSWORD}}" if a.opts.accounts and a.opts.accounts.get(start_url)
                    else ("no account yet: if the site demands one, register with {{EMAIL}} / {{NEW_PASSWORD}}" if a.opts.create_accounts
                          else "creating accounts is NOT allowed for this candidate: if the site demands one, finish with needs_review"))
        self._say(f"AI agent started on {host or 'the company site'}", llm_calls_allowed=cfg.max_llm_calls_per_job)
        seen: Counter[str] = Counter()
        replayed = False
        for step in range(1, cfg.max_steps + 1):
            page = ex.page if not ex.page.is_closed() else (a._active if not a._active.is_closed() else page)
            ex.page = page
            snap = await observe(page, self.data.email, masks=masks)
            if snap.digest == "busy":
                await page.wait_for_timeout(1500)
                continue
            # --- decisions that never need the LLM ---
            if await a._success(page, start_url):
                return await self._applied(page, ex, "confirmation text", step - 1)
            if stop := await a._captcha(page):
                return await self._review(page, stop)
            if why := await a._blocked(page):
                return await self._review(page, why)
            if snap.fields and await a._otp_wall(page):  # a one-time code: read from the mailbox by the program, typed locally, never shown to the model
                self.otp_tries += 1
                if self.otp_tries > 2:
                    return await self._review(page, "the site did not accept the verification code from the email")
                self._say("Reading the verification code from your email")
                if (why := await a._enter_otp(page, self.job, page.url)):
                    return await self._review(page, why)
                ex.page = a._active
                self._say("Verification code entered")
                continue
            if not snap.fields and (reason := await a._verification_wall(page, self.data)):
                if await a._verify_by_gmail(page, page.url, self.job):
                    ex.page = a._active
                    self._say("Email verified through your mailbox")
                    continue
                return await self._review(page, reason)
            for f in snap.fields:  # a REQUIRED payment / bank / government-ID field can only be filled by the person: stop before touching anything
                lbl = f"{f.get('label') or ''} {f.get('name') or ''}"
                if f.get("required") and guards.SENSITIVE_RX.search(lbl):
                    return await self._review(page, f"the form requires '{(f.get('label') or f.get('name') or '')[:60]}' (payment / bank / government ID): "
                                                    "the agent never fills those, apply by hand")
            seen[snap.digest] += 1
            if seen[snap.digest] >= GIVE_UP_AFTER_SAME_PAGE:
                return await self._review(page, "the page stopped changing and the agent had nothing new to try", True)
            if seen[snap.digest] == 3:
                self.feedback += "\nSTUCK: this exact page has been shown 3 times and nothing changed. Try a DIFFERENT approach now (another button, scroll targets, fix the error) or finish with needs_review."
            if not replayed and known.get("entry_clicks") and len(snap.fields) < 2:  # the way in that worked last time: no LLM call needed
                replayed, clicked = True, False
                before = set(page.context.pages)
                for text in known["entry_clicks"]:
                    if await a._click_text(page, "^\\s*" + re.escape(text) + "\\s*$") == "":
                        self._say(f"Followed the known way in: '{text[:40]}'")
                        await page.wait_for_timeout(1800)
                        ex.page = await a._follow_new_tab(page, before)
                        clicked = True
                        break
                if clicked:
                    continue
            # --- ask the LLM ---
            prompt = step_prompt(snapshot=render(snap), facts=facts, job_line=f"{self.job.title} at {self.job.company}", step=step, max_steps=cfg.max_steps,
                                 history=self.history, feedback=self.feedback.strip(), unknown=list(ex.unknown), accounts=accounts,
                                 known_path=Playbook.describe(known) if known else "")
            self.feedback = ""
            try:
                obj = await self._ask(prompt)
                actions = parse_actions(obj, snap, cfg.max_actions_per_step)
            except AgentUnavailable as e:
                if self.calls <= 1 and not self.history:
                    if (reason := str(e)[:100]) != a._rules_why:  # never started: the rules carry on, with ONE clear line (not one per job)
                        a._rules_why = reason
                        log.info("AI unavailable (%s): using rules", reason)
                    return None
                log.info("AI agent stopped: %s", str(e)[:100])
                return await self._review(page, "the AI agent stopped because the LLM is unavailable or its daily limit was reached")
            except ActionError as e:
                if str(e) == "limit":
                    return await self._review(page, f"the AI agent used its allowance of {cfg.max_llm_calls_per_job} LLM calls for this job")
                self.feedback = f"PROBLEM with your last reply: {e}"
                self._record(step=step, url=snap.url, rejected=str(e)[:200])
                self._say("Reply rejected: " + str(e)[:80])
                continue
            if note := str(obj.get("thought_summary", ""))[:140]:
                self._say(note, step=step)
            results: list[str] = []
            try:
                for act in actions:
                    desc = act.describe(snap)
                    if act.name == "finish":
                        res = await self._finish(act, ex.page, ex, start_url, step)
                        if res is not None:
                            self._record(step=step, url=snap.url, actions=[desc], result=res.status)
                            return res
                        results.append("finish: rejected")
                        break
                    try:
                        out = await ex.run(act, snap)
                    except ActionError as e:
                        results.append(f"{desc}: REFUSED/FAILED - {e}")
                        break
                    except Terminate:
                        raise
                    except Exception as e:  # noqa: BLE001 - one odd widget must not end the job
                        results.append(f"{desc}: FAILED ({type(e).__name__}: {str(e).splitlines()[0][:90]})")
                        break
                    results.append(out.text)
                    if out.changed:
                        await self._account_followup(ex.page, ex)
                        break
            except Terminate as t:
                self._record(step=step, url=snap.url, terminal=t.result.reason[:200])
                return t.result
            if results:
                self._say(results[-1] if len(results) == 1 else f"{len(results)} actions, last: {results[-1]}", step=step)
            self.history.extend(results)
            self.feedback += "\n".join(results)
            self._record(step=step, url=snap.url, actions=[x.describe(snap) for x in actions], results=results, llm_calls=self.calls)
        return await self._review(ex.page, f"the AI agent needed more than {cfg.max_steps} steps", True)
