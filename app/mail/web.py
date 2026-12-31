"""Gmail in the user's browser (the session saved by 'Connect Gmail'). Read-only: it only searches and opens mail. Bodies are never logged.

The search uses Gmail's own `after:<epoch>` and `in:anywhere` (spam and promotions included), so mail from before the action is never even listed."""
from __future__ import annotations

import contextlib
import logging
from pathlib import Path
from urllib.parse import quote

from app.mail import MailError, MailReader
from app.mail.extract import MailMessage
from app.teach.mailbox import INBOX, clear_expired, mark_expired, state_path

log = logging.getLogger(__name__)
WORDS = "(verify OR verification OR confirm OR activate OR code OR otp OR passcode OR \"one-time\" OR \"sign in\" OR login)"
MAX_OPEN = 3


class GmailWebReader(MailReader):
    name = "browser"

    def __init__(self, browser, folder: str | Path, llm=None, poll_seconds: float = 6.0) -> None:  # noqa: ANN001
        super().__init__(llm, poll_seconds)
        self.browser, self.folder = browser, Path(folder)

    async def status(self) -> str:
        from app.teach.mailbox import gmail_status
        return gmail_status(self.folder)

    async def fetch(self, hint: str, since: float) -> list[MailMessage]:
        sp = state_path(self.folder)
        if not sp.exists():
            raise MailError("Gmail is not connected")
        query = f"in:anywhere after:{int(since)} {WORDS}"
        ctx = await self.browser.new_context(storage_state=str(sp))
        out: list[MailMessage] = []
        try:
            tab = await ctx.new_page()
            url = f"{INBOX}#search/{quote(query)}"
            await tab.goto(url, wait_until="domcontentloaded")
            try:
                await tab.wait_for_selector("tr.zA", timeout=15000)
            except Exception:  # noqa: BLE001 - nothing yet, or the session is gone
                if "accounts.google.com" in tab.url:
                    mark_expired(self.folder)
                    raise MailError("the saved Gmail session expired: connect Gmail again") from None
                return []
            clear_expired(self.folder)
            rows = min(MAX_OPEN, await tab.locator("tr.zA").count())
            for i in range(rows):
                if i:
                    await tab.goto(url, wait_until="domcontentloaded")
                    await tab.wait_for_selector("tr.zA", timeout=15000)
                await tab.locator("tr.zA").nth(i).click()
                await tab.wait_for_selector("div.a3s", timeout=15000)
                subject = await tab.locator("h2.hP").first.inner_text() if await tab.locator("h2.hP").count() else ""
                sender = ""
                with contextlib.suppress(Exception):
                    sender = await tab.locator("span.gD").first.get_attribute("email") or ""
                body = await tab.locator("div.a3s").first.inner_text()
                links = await tab.eval_on_selector_all("div.a3s a[href]", "els => els.map(e => [(e.innerText || '').trim(), e.href])")
                out.append(MailMessage(sender=sender, subject=subject, received=0.0, body=body, links=[(t, h) for t, h in links]))
        finally:
            await ctx.close()
        return out  # newest first (Gmail's own order); `received` is unknown but the search already limited it to mail after `since`

