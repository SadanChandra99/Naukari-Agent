"""Read verification links and one-time codes from the user's mailbox (read-only) so an application can continue by itself.

    MailReader.find_verification_link(hint, since) -> link or ''
    MailReader.find_otp(hint, since)               -> code or ''
    MailReader.status() / latest_summary()         -> for the Edit-user page (never the body of an email)

`hint` = words that name the site (its host, the company); `since` = epoch seconds: ONLY mail received after it is used, so an old code is never typed.
Nothing is ever sent, deleted, moved, archived or marked as read. Email bodies are never logged.
"""
from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

from app.mail.extract import MailMessage, extract_otp, pick_link, relevance
from app.user_env import UserEnv

log = logging.getLogger(__name__)
POLL_SECONDS = 6.0


class MailReader(ABC):
    name = "base"

    def __init__(self, llm: Any = None, poll_seconds: float = POLL_SECONDS) -> None:
        self.llm, self.poll_seconds = llm, poll_seconds

    @abstractmethod
    async def fetch(self, hint: str, since: float) -> list[MailMessage]:
        """Mail received after `since`, newest first (spam and promotions included). Raises MailError when the mailbox cannot be read."""

    @abstractmethod
    async def status(self) -> str:
        """'connected' | 'not_connected' | 'expired'"""

    async def latest_summary(self) -> dict[str, str] | None:
        """Subject and sender of the newest email of the last day (for 'Test Gmail'); nothing else about it."""
        msgs = await self.fetch("", time.time() - 86400)
        return {"subject": msgs[0].subject[:120], "sender": msgs[0].sender[:120]} if msgs else None

    def _ranked(self, msgs: list[MailMessage], hint: str, since: float) -> list[MailMessage]:
        fresh = [m for m in msgs if not m.received or m.received >= since]  # a stale mail is never used
        return sorted(fresh, key=lambda m: (relevance(m, hint), m.received), reverse=True)

    async def _poll(self, hint: str, since: float, wait_s: float, pick, resend=None):  # noqa: ANN001, ANN202
        deadline = time.monotonic() + wait_s
        resent = False
        while True:
            for m in self._ranked(await self.fetch(hint, since), hint, since):
                if (got := await pick(m)):
                    return got, m
            now = time.monotonic()
            if now >= deadline:
                return "", None
            if resend is not None and not resent and now >= deadline - wait_s / 2:  # half the time has passed and nothing came: ask once more
                resent = True
                if await resend():
                    since = time.time() - 5  # the first mail is of no use any more; only the one sent now counts
            await asyncio.sleep(min(self.poll_seconds, max(0.0, deadline - now)))

    async def find_otp(self, hint: str, since: float, wait_s: float = 120, resend=None) -> str:  # noqa: ANN001
        async def pick(m: MailMessage) -> str:
            return extract_otp(m.subject, m.body) or await self._otp_by_llm(m)
        code, _m = await self._poll(hint, since, wait_s, pick, resend)
        return code

    async def find_verification_link(self, hint: str, since: float, wait_s: float = 120) -> tuple[str, MailMessage | None]:
        """(link, the message it came from) so the caller can check that the mail really came from the site."""
        async def pick(m: MailMessage) -> str:
            return pick_link(m.links)
        link, m = await self._poll(hint, since, wait_s, pick)
        return link, m

    async def _otp_by_llm(self, m: MailMessage) -> str:
        """Only when the regex found nothing: ask the AI about a REDACTED snippet (no addresses, no links). Counts toward the AI's budget."""
        from app.ai.provider import NullProvider, extract_json
        llm = self.llm
        if llm is None or isinstance(llm, NullProvider) or llm.usable():
            return ""
        import re
        snippet = re.sub(r"https?://\S+", "[link]", re.sub(r"[\w.+-]+@[\w-]+\.[\w.-]+", "[email]", f"{m.subject}\n{m.body}"))[:700]
        try:
            obj = extract_json(await llm.complete("You extract one-time codes from emails. Reply with JSON only.",
                                                  f'Email snippet:\n{snippet}\n\nReturn {{"code": "<the verification code, copied exactly>"}} or {{"code": null}} if there is none.',
                                                  json_mode=True, max_tokens=60))
        except Exception:  # noqa: BLE001 - any AI failure just means "no code found"
            return ""
        code = str(obj.get("code") or "").strip().replace(" ", "")
        return code if 4 <= len(code) <= 8 and code.isalnum() and code in snippet.replace(" ", "") else ""  # it must really be in the mail


class MailError(Exception):
    """The mailbox could not be read (not signed in, wrong app password, network)."""


def reader_for(folder: str | Path | None, browser: Any = None, llm: Any = None, env: UserEnv | None = None) -> MailReader | None:
    """The best way to read this user's mail: a Google app password over IMAP when one is configured (most reliable), else the Gmail session
    saved by 'Connect Gmail' (needs a browser). None when neither is set up."""
    from app.mail.imap import ImapReader
    from app.mail.web import GmailWebReader
    from app.teach.mailbox import is_connected
    env = env or UserEnv(folder)
    addr, app_pw = env.get("GMAIL_ADDRESS"), env.get("GMAIL_APP_PASSWORD")
    if addr and app_pw:
        return ImapReader(addr, app_pw, llm=llm, folder=folder)
    if folder is not None and browser is not None and is_connected(folder):
        return GmailWebReader(browser, folder, llm=llm)
    return None


def method_for(folder: str | Path | None, env: UserEnv | None = None) -> str:
    """'imap' | 'browser' | '' - which way is set up (for the Edit-user page)."""
    from app.teach.mailbox import is_connected
    env = env or UserEnv(folder)
    if env.get("GMAIL_ADDRESS") and env.get("GMAIL_APP_PASSWORD"):
        return "imap"
    return "browser" if folder is not None and is_connected(folder) else ""
