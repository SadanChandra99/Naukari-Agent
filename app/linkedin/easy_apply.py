"""LinkedIn Easy Apply: drive the multi-step modal with the same generic form engine used for company sites.

Per step: read every visible control inside the modal, answer each from the user's data (profile -> saved answers -> LLM, never a
guess on LinkedIn), upload the resume only if none is already selected, then Next / Review / Submit. If a required question cannot be
answered truthfully, the half-finished application is DISCARDED, the question goes to the user's inbox (QAAgent.answer does that), and the
job is marked needs_input. Success is only claimed when LinkedIn shows its "application sent" confirmation.
"""
from __future__ import annotations

import json
import logging
import re

from pathlib import Path

from playwright.async_api import Page

from app.ai.qa_agent import QAAgent
from app.config import BrowserCfg, ProfileData
from app.db import models as m
from app.errors import AgentError
from app.jobs import JobPosting
from app.linkedin import selectors as _sel  # noqa: F401
from app.linkedin.guard import li_click
from app.linkedin.job_search import job_page_url
from app.linkedin.proof import save_proof
from app.linkedin.session import dump_debug, li_goto
from app.naukri.browser import exists, find
from app.naukri.external_apply import EXTRACT_JS, ExternalApplier
from app.naukri.job_apply import ApplyResult
from app.naukri.selectors import sel

log = logging.getLogger(__name__)

# The shared extractor, limited to the modal so nothing from the job page behind it is touched.
_QUERY = "document.querySelectorAll('input, textarea, select')"
EXTRACT_IN_MODAL = EXTRACT_JS.replace(_QUERY, "((window.__agRoot && document.querySelector(window.__agRoot)) || document).querySelectorAll('input, textarea, select')")
assert EXTRACT_IN_MODAL != EXTRACT_JS, "EXTRACT_JS changed: update the scoped query in linkedin/easy_apply.py"


_STEP_SNAPSHOTS = {"left": 8}  # per process: enough to see the real modal once, not enough to fill the disk


class DailyLimitReached(AgentError):
    """LinkedIn says no more Easy Apply applications today: stop applying for the rest of the day."""


class EasyApplier:
    def __init__(self, bc: BrowserCfg, qa: QAAgent, external: ExternalApplier, max_steps: int = 12, proof_dir: Path | None = None) -> None:
        self.bc, self.qa, self.ext, self.max_steps, self.proof_dir = bc, qa, external, max_steps, proof_dir

    async def _modal_css(self, page: Page) -> str:
        for css in sel("li_modal"):
            try:
                if await page.locator(css).first.is_visible():
                    return css
            except Exception:  # noqa: BLE001
                continue
        return ""

    async def _in_modal(self, page: Page, root: str, key: str):
        """A control inside the Easy Apply dialog only (the page behind it has its own Next/Review buttons)."""
        for css in sel(key):
            try:
                loc = page.locator(root).first.locator(css).first
                if await loc.count() and await loc.is_visible() and await loc.is_enabled():
                    return loc
            except Exception:  # noqa: BLE001
                continue
        return None

    async def _discard(self, page: Page) -> None:
        """Leave no half-filled draft behind: dismiss the modal and confirm the discard."""
        try:
            if dismiss := await find(page, "li_modal_dismiss", 1500):
                await li_click(self.bc, dismiss)
            if confirm := await find(page, "li_modal_discard", 2500):
                await li_click(self.bc, confirm)
        except Exception as e:  # noqa: BLE001
            log.warning("could not discard the Easy Apply draft: %s", type(e).__name__)

    async def apply(self, page: Page, job: JobPosting, data: ProfileData, profile: str, resume_path: str) -> ApplyResult:
        await li_goto(page, job_page_url(job), self.bc)
        if await exists(page, "li_no_longer", 1500):
            return ApplyResult(m.SKIPPED, "LinkedIn: no longer accepting applications")
        if await exists(page, "li_limit_banner", 800):
            raise DailyLimitReached("LinkedIn Easy Apply limit reached for today")
        btn = await find(page, "li_apply_button", 8000)
        if btn is None:
            await dump_debug(page, "no-apply-button")
            return ApplyResult(m.FAILED, "apply button not found (page changed or already applied)")
        label = ((await btn.inner_text()) + " " + (await btn.get_attribute("aria-label") or "")).lower()
        if re.match(r"\s*applied", label):
            return ApplyResult(m.SKIPPED, "already applied on LinkedIn")
        if "easy apply" not in label:
            return ApplyResult(m.FAILED, "not an Easy Apply job")
        await li_click(self.bc, btn)
        root = ""
        for _ in range(16):  # the modal takes a moment
            if root := await self._modal_css(page):
                break
            if await exists(page, "li_limit_banner", 300):
                raise DailyLimitReached("LinkedIn Easy Apply limit reached for today")
            await page.wait_for_timeout(500)
        if not root:
            await dump_debug(page, "no-modal")
            return ApplyResult(m.FAILED, "the Easy Apply form did not open")
        try:
            return await self._steps(page, job, data, profile, resume_path, root)
        except DailyLimitReached:
            await self._discard(page)
            raise
        except Exception as e:  # noqa: BLE001 - leave a clean page for the next job
            await self._discard(page)
            return ApplyResult(m.FAILED, f"Easy Apply error: {type(e).__name__}: {str(e)[:100]}")

    async def _steps(self, page: Page, job: JobPosting, data: ProfileData, profile: str, resume_path: str, root: str) -> ApplyResult:
        # Following the company is a side effect on the user's account that they did not ask for.
        try:
            follow = await find(page, "li_follow_company", 600, visible=False)
            if follow is not None and await follow.evaluate("e => e.tagName") == "INPUT" and await follow.is_checked():
                await follow.uncheck(force=True)
        except Exception:  # noqa: BLE001
            pass
        last_sig, stuck = "", 0
        for step in range(1, self.max_steps + 1):
            if await exists(page, "li_modal_success", 800):
                proof = await save_proof(page, self.proof_dir, job.job_id)
                await self._close(page)
                return ApplyResult(m.APPLIED, f"Easy Apply sent ({step - 1} step(s))" + (f" | {proof}" if proof else ""))
            await page.evaluate("r => { window.__agRoot = r }", root)
            fields = await page.evaluate(EXTRACT_IN_MODAL)
            if _STEP_SNAPSHOTS["left"] > 0:  # the real Easy Apply form has not been observed yet: keep what it looks like
                _STEP_SNAPSHOTS["left"] -= 1
                await dump_debug(page, f"easy-step{step}")
            if await exists(page, "li_resume_selected", 400):  # reuse the resume already on the account instead of uploading another
                fields = [f for f in fields if f["type"] != "file"]
            sig = json.dumps([(f.get("label"), f.get("value"), f.get("invalid")) for f in fields])
            stuck = stuck + 1 if sig == last_sig else 0
            last_sig = sig
            if stuck >= 2:
                err = await find(page, "li_modal_error", 500)
                reason = (await err.inner_text()).strip()[:120] if err else "the form kept rejecting the answers"
                await self._discard(page)
                return ApplyResult(m.FAILED, f"LinkedIn would not accept the form: {reason}")
            missing = await self.ext._fill_fields(page, fields, job, data, profile, resume_path)
            if missing:
                await self._discard(page)
                return ApplyResult(m.NEEDS_INPUT, "waiting for your answer: " + "; ".join(missing[:4]))
            for key in ("li_modal_submit", "li_modal_review", "li_modal_next"):
                nxt = await self._in_modal(page, root, key)
                if nxt is not None:
                    await li_click(self.bc, nxt)
                    await page.wait_for_timeout(1200)
                    if key == "li_modal_submit":
                        if await exists(page, "li_modal_success", 6000):
                            proof = await save_proof(page, self.proof_dir, job.job_id)
                            await self._close(page)
                            return ApplyResult(m.APPLIED, "Easy Apply sent" + (f" | {proof}" if proof else ""))
                        err = await find(page, "li_modal_error", 800)
                        if err is None:
                            return ApplyResult(m.FAILED, "submitted but LinkedIn showed no confirmation")
                    break
            else:
                await self._discard(page)
                return ApplyResult(m.FAILED, "no Next / Review / Submit button in the Easy Apply form")
        await self._discard(page)
        return ApplyResult(m.FAILED, f"Easy Apply needed more than {self.max_steps} steps")

    async def _close(self, page: Page) -> None:
        for key in ("li_modal_done", "li_modal_dismiss"):
            if b := await find(page, key, 1200):
                try:
                    await li_click(self.bc, b)
                except Exception:  # noqa: BLE001
                    pass
                return
