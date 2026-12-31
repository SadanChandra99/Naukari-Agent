"""Email challenges on company sites: a verification LINK to open, or a one-time CODE (OTP) to type, read from the user's own mailbox.

Used by the rule engine and by the AI agent. The mailbox is read-only (app/mail). Only mail received AFTER the action that made the site send it
is used, so an old code is never typed. The code is typed by the program and never reaches an AI or a log. If the mailbox is not connected, or no
mail arrives in time, the job stops with needs_review (a notification with the job link is sent) - the agent never guesses a code.
CAPTCHAs are never solved here.
"""
from __future__ import annotations

import logging
import re
import time
from urllib.parse import urlparse

from playwright.async_api import Page

from app.logging_setup import register_secret
from app.mail import MailError, reader_for
from app.mail.extract import NOT_OTP_FIELD, OTP_FIELD, OTP_PAGE_RX, MailMessage, relevance
from app.naukri.site_accounts import site_key

log = logging.getLogger(__name__)

TAG_OTP_JS = """([fieldRx, notRx]) => {
  const fr = new RegExp(fieldRx, 'i'), nr = new RegExp(notRx, 'i');
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden';
  document.querySelectorAll('[data-otp-box]').forEach(e => e.removeAttribute('data-otp-box'));
  const ok = e => vis(e) && !e.disabled && !e.readOnly && !['hidden','checkbox','radio','submit','button','file','password','email','date'].includes(e.type);
  const ins = [...document.querySelectorAll('input')].filter(ok);
  const label = e => [e.name, e.id, e.placeholder, e.getAttribute('aria-label'), ...[...(e.labels || [])].map(l => l.innerText)].join(' ');
  let n = 0;
  const split = ins.filter(e => e.maxLength === 1);  // one box per digit
  if (split.length >= 4) { split.forEach(e => { e.setAttribute('data-otp-box', '1'); n++; }); return {n, split: true}; }
  for (const e of ins) {
    const t = label(e);
    if (e.autocomplete === 'one-time-code' || (fr.test(t) && !nr.test(t))) { e.setAttribute('data-otp-box', '1'); n++; break; }
  }
  return {n, split: false};
}"""
RESEND_RX = r"resend|send (the |a )?(code|otp|email) again|send again|didn.?t (get|receive)|get a new code|request (a )?new code"
VERIFY_BUTTON_RX = r"^\s*(verify|submit|continue|confirm|next|sign ?in|log ?in|proceed|validate|done)\b"


class EmailChallenge:
    """Mixed into ExternalApplier (needs: self.opts, self.qa, self._active, self._needs_review)."""

    _job_started = 0.0
    _last_action_at = 0.0
    _wall_since = 0.0

    # ---- helpers ------------------------------------------------------------------------- #
    def _mail_reader(self, page: Page):  # noqa: ANN202
        from app.ai.provider import NullProvider
        llm = self.qa.llm if self.qa.llm is not None and not isinstance(self.qa.llm, NullProvider) else None
        env = self.opts.accounts.env if self.opts.accounts else None
        try:
            return reader_for(self.opts.folder, page.context.browser, llm=llm, env=env)
        except Exception as e:  # noqa: BLE001
            log.warning("mailbox not available: %s", type(e).__name__)
            return None

    def _mail_hint(self, job, url: str) -> str:  # noqa: ANN001
        return f"{site_key(url)} {getattr(job, 'company', '') or ''}".strip()

    def _mail_wait(self) -> float:
        return float(self.opts.agent.mail_wait_seconds) if self.opts.agent is not None else 120.0

    def _mail_since(self) -> float:
        """Only mail after this counts: a little before the last action the program took (the one that made the site send the mail)."""
        if not self._wall_since:
            self._wall_since = max(self._job_started - 5, (self._last_action_at or self._job_started) - 10)
        return self._wall_since

    def note_action(self) -> None:
        self._last_action_at = time.time()

    # ---- an OTP wall --------------------------------------------------------------------- #
    async def _otp_wall(self, page: Page) -> bool:
        """The page asks for a one-time code: tags its input box(es) and says whether it is really an OTP step (not 'promo code' / 'pin code')."""
        try:
            res = await page.evaluate(TAG_OTP_JS, [OTP_FIELD.pattern, NOT_OTP_FIELD.pattern])
            if not res["n"]:
                return False
            if res["split"] or await page.locator("[data-otp-box][autocomplete='one-time-code']").count():
                return True
            return bool(OTP_PAGE_RX.search((await page.inner_text("body", timeout=3000))[:4000]))
        except Exception:  # noqa: BLE001 - navigating
            return False

    async def _click_resend(self, page: Page) -> bool:
        try:
            el = page.get_by_role("button", name=re.compile(RESEND_RX, re.I)).or_(page.get_by_role("link", name=re.compile(RESEND_RX, re.I))).first
            if await el.count() and await el.is_visible():
                await el.click(timeout=4000)
                return True
        except Exception:  # noqa: BLE001
            pass
        return False

    async def _type_otp(self, page: Page, code: str) -> None:
        """One box: fill it. One box per digit: type digit by digit (most pages move to the next box by themselves; if not, fill them one by one)."""
        boxes = page.locator("[data-otp-box]")
        n = await boxes.count()
        if n <= 1:
            await boxes.first.fill(code)
            return
        await boxes.first.click()
        await page.keyboard.type(code, delay=70)
        got = "".join([(await boxes.nth(i).input_value()) for i in range(n)])
        if got != code[:n]:
            for i, ch in enumerate(code[:n]):
                await boxes.nth(i).fill(ch)

    async def _submit_otp(self, page: Page) -> None:
        btn = page.get_by_role("button", name=re.compile(VERIFY_BUTTON_RX, re.I)).first
        try:
            if await btn.count() and await btn.is_visible():
                await btn.click(timeout=4000)
            else:
                await page.keyboard.press("Enter")
        except Exception:  # noqa: BLE001
            await page.keyboard.press("Enter")
        await page.wait_for_timeout(2500)

    async def _read_otp(self, page: Page, job, url: str) -> tuple[str, str]:  # noqa: ANN001
        """(code, '') or ('', the reason it could not be read). The reason is shown to the user."""
        email = self._account_email or "your email"
        reader = self._mail_reader(page)
        if reader is None:
            return "", (f"the site sent a verification code to {email}, but your mailbox is not connected so the agent cannot read it: connect Gmail "
                        "(Edit user, Connect Gmail), or enter the code by hand, then run again")
        try:
            code = await reader.find_otp(self._mail_hint(job, url), self._mail_since(), self._mail_wait(), lambda: self._click_resend(page))
        except MailError as e:
            return "", f"could not read the verification email: {e}"
        if not code:
            return "", f"no email with a verification code arrived within {int(self._mail_wait())}s (check the spam folder and the address {email})"
        register_secret(code)  # never in a log, whatever happens next
        return code, ""

    async def _enter_otp(self, page: Page, job, url: str) -> str:  # noqa: ANN001
        """Read the code from the mailbox and type it. Returns '' on success, else the reason to stop with needs_review."""
        code, why = await self._read_otp(page, job, url)
        if why:
            return why
        await self._type_otp(page, code)
        await self._submit_otp(page)
        self._wall_since = 0.0  # the next wall gets its own start time
        log.info("verification code read from your mailbox and entered", extra={"ctx": {"site": url[:80]}})
        return ""

    # ---- a verification LINK ------------------------------------------------------------- #
    def _link_trusted(self, link: str, msg: MailMessage | None, hint: str, start_url: str) -> bool:
        """Only open a link that belongs to the site (or an email provider / ATS it uses), or that came in a mail that names the site."""
        from app.agent_apply import guards  # imported here: app.agent_apply imports external_apply, which imports this module
        extra = self.opts.agent.extra_allowed_domains if self.opts.agent is not None else []
        if guards.host_allowed(link, start_url, extra):
            return True
        return bool(msg is not None and relevance(msg, hint) >= 2)

    async def _verify_by_gmail(self, page: Page, url: str, job=None) -> bool:  # noqa: ANN001
        """'Verify your email': find the company's verification mail, open its link in a NEW tab of this browser, and carry on from there."""
        reader = self._mail_reader(page)
        if reader is None:
            return False
        hint = self._mail_hint(job, url) if job is not None else site_key(url)
        try:
            link, msg = await reader.find_verification_link(hint, self._mail_since(), self._mail_wait())
        except MailError as e:
            log.warning("verification email could not be read: %s", str(e)[:100])
            return False
        except Exception as e:  # noqa: BLE001
            log.warning("verification by email failed: %s", type(e).__name__)
            return False
        if not link:
            return False
        if not self._link_trusted(link, msg, hint, url):
            log.warning("a verification link was found but it does not belong to the site (%s): not opened", urlparse(link).hostname or "?")
            return False
        tab = await page.context.new_page()
        try:
            await tab.goto(link, wait_until="domcontentloaded", timeout=45000)
        except Exception:  # noqa: BLE001
            await tab.close()
            return False
        await tab.wait_for_timeout(3000)
        self._active = tab
        self._wall_since = 0.0
        log.info("email verified through the mailbox", extra={"ctx": {"site": url[:80]}})
        return True
