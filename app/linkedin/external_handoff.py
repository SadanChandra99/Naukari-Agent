"""LinkedIn "Apply" -> the employer's own site / ATS. LinkedIn only provides the doorway; the form is filled by the generic engine
from the user's profile data, CV and saved answers. Required facts that are missing go to the user's inbox (never guessed)."""
from __future__ import annotations

import logging
import re
from urllib.parse import parse_qs, urlparse

from pathlib import Path

from playwright.async_api import Page

from app.config import BrowserCfg, ProfileData
from app.db import models as m
from app.jobs import JobPosting
from app.linkedin import selectors as _sel  # noqa: F401
from app.linkedin.ats import detect_vendor, pre_form
from app.linkedin.guard import li_click
from app.linkedin.job_search import job_page_url
from app.linkedin.proof import save_proof
from app.linkedin.session import dump_debug, li_goto
from app.naukri.browser import find
from app.naukri.external_apply import ExternalApplier
from app.naukri.job_apply import ApplyResult

log = logging.getLogger(__name__)


def is_linkedin_url(url: str) -> bool:
    host = urlparse(url).netloc.lower()
    return host == "linkedin.com" or host.endswith(".linkedin.com")


class ExternalHandoff:
    def __init__(self, bc: BrowserCfg, external: ExternalApplier, skip_sites: list[str] | None = None, proof_dir: Path | None = None) -> None:
        self.bc, self.ext, self.proof_dir = bc, external, proof_dir
        self.skip_sites = [s.lower().strip() for s in (skip_sites or []) if s.strip()]

    @staticmethod
    def destination_of(href: str) -> str:
        """LinkedIn's Apply link is https://www.linkedin.com/safety/go/?url=<employer url>: the employer URL is right there."""
        u = urlparse(href or "")
        if is_linkedin_url(href or "") and u.path.startswith("/safety/go"):
            return (parse_qs(u.query).get("url") or [""])[0]
        return ""

    async def _open_destination(self, page: Page, btn) -> Page:
        """Return the page that shows the employer's site. A safety/go link is followed straight to its target in a new tab (no click on
        linkedin.com needed); anything else is clicked, and the "leaving LinkedIn" page is passed through."""
        ctx = page.context
        direct = self.destination_of(await btn.get_attribute("href") or "") if await btn.evaluate("e => e.tagName") == "A" else ""
        if direct.startswith(("http://", "https://")):
            tab = await ctx.new_page()
            await tab.goto(direct, wait_until="domcontentloaded")
            return tab
        before = set(ctx.pages)
        try:
            async with ctx.expect_page(timeout=9000) as pi:
                await li_click(self.bc, btn)
            dest = await pi.value
        except Exception:  # noqa: BLE001 - same-tab navigation, or an interstitial first
            await page.wait_for_timeout(2500)
            new = [p for p in ctx.pages if p not in before]
            dest = new[0] if new else page
        for _ in range(8):  # "You are about to leave LinkedIn" style interstitial: continue; wait for the real site
            try:
                await dest.wait_for_load_state("domcontentloaded", timeout=20000)
            except Exception:  # noqa: BLE001
                pass
            if not is_linkedin_url(dest.url) and dest.url != "about:blank":
                return dest
            cont = await find(dest, "li_leave_continue", 1500)
            if cont is not None and re.search(r"leave|continue|proceed", (await dest.inner_text("body"))[:1500], re.I):
                try:
                    await li_click(self.bc, cont)
                except Exception:  # noqa: BLE001
                    pass
            await dest.wait_for_timeout(1500)
        return dest

    async def apply(self, page: Page, job: JobPosting, data: ProfileData, profile: str, resume_path: str) -> ApplyResult:
        await li_goto(page, job_page_url(job), self.bc)
        btn = await find(page, "li_apply_button", 8000)
        if btn is None:
            await dump_debug(page, "no-apply-button")
            return ApplyResult(m.FAILED, "apply button not found")
        if re.search(r"easy apply", (await btn.inner_text()) + (await btn.get_attribute("aria-label") or ""), re.I):
            return ApplyResult(m.FAILED, "this is an Easy Apply job, not an external one")
        res = ApplyResult(m.NEEDS_REVIEW, "company site not attempted")
        for attempt in range(1, self.ext.opts.max_attempts + 1):
            dest = await self._open_destination(page, btn)
            try:
                if is_linkedin_url(dest.url):
                    return ApplyResult(m.FAILED, "the Apply button stayed on LinkedIn (no employer site opened)")
                vendor = detect_vendor(dest.url, (await dest.content())[:20000])
                host = urlparse(dest.url).netloc.lower()
                if hit := next((s for s in self.skip_sites if s in host or s == vendor), None):
                    return ApplyResult(m.SKIPPED, f"skipped by your settings ({hit}): {host}")
                job.external_url = dest.url
                note = await pre_form(dest, vendor) if vendor else ""
                r = await self.ext.fill_and_submit(dest, job, data, profile, resume_path)
                tag = f"[{vendor or 'company site'}{' / ' + note if note else ''}] "
                if r.status == m.APPLIED:
                    final = getattr(self.ext, "_active", None) or dest  # the tab the form ended on (a sign-in may have moved it)
                    proof = await save_proof(final, self.proof_dir, job.job_id)
                    return ApplyResult(m.APPLIED, tag + r.reason + f" | {r.url or dest.url}" + (f" | {proof}" if proof else ""))
                status = (m.NEEDS_INPUT if r.reason.startswith("could not answer required field") and "cover letter" not in r.reason.lower()
                          else m.NEEDS_REVIEW)
                res = ApplyResult(status, tag + r.reason)
                if not r.retryable or status == m.NEEDS_INPUT:
                    return res
            except Exception as e:  # noqa: BLE001 - a crashed attempt is retried, not fatal
                log.warning("external attempt %d crashed: %s", attempt, type(e).__name__)
                res = ApplyResult(m.NEEDS_REVIEW, f"company site error: {type(e).__name__}")
            finally:
                for p in list(page.context.pages):
                    if p is not page and not p.is_closed():
                        await p.close()  # never leave stray employer tabs open
            await li_goto(page, job_page_url(job), self.bc)
            btn = await find(page, "li_apply_button", 8000)
            if btn is None:
                break
        return res
