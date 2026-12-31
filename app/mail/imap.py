"""Read-only Gmail over IMAP with a Google APP PASSWORD (not the Gmail password). Standard library only.

Folders are opened read-only and messages fetched with BODY.PEEK, so nothing is marked as read, moved or deleted; nothing is ever sent.
All Mail and Spam are both searched (so promotions and spam are covered). Bodies are never logged."""
from __future__ import annotations

import asyncio
import email
import imaplib
import logging
import re
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parsedate_to_datetime

from app.logging_setup import register_secret
from app.mail import MailError, MailReader
from app.mail.extract import MailMessage

log = logging.getLogger(__name__)
HOST = "imap.gmail.com"
FOLDERS = ('"[Gmail]/All Mail"', '"[Gmail]/Spam"', "INBOX")
MAX_PER_FOLDER = 8
_HREF = re.compile(r"""<a\b[^>]*?href=["']([^"']+)["'][^>]*>(.*?)</a>""", re.I | re.S)
_TAG = re.compile(r"<[^>]+>")
_STYLE = re.compile(r"<(style|script)\b.*?</\1>", re.I | re.S)


def _decode(v: str | None) -> str:
    try:
        return str(make_header(decode_header(v or "")))
    except Exception:  # noqa: BLE001
        return v or ""


def _parts(msg: Message) -> tuple[str, str]:
    plain, html = [], []
    for part in msg.walk():
        if part.get_content_maintype() != "text" or part.get_filename():
            continue
        raw = part.get_payload(decode=True) or b""
        text = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
        (html if part.get_content_subtype() == "html" else plain).append(text)
    return "\n".join(plain), "\n".join(html)


def parse(raw: bytes, internal_date: float = 0.0) -> MailMessage:
    msg = email.message_from_bytes(raw)
    plain, html = _parts(msg)
    links = [(re.sub(r"\s+", " ", _TAG.sub("", t)).strip(), h.replace("&amp;", "&")) for h, t in _HREF.findall(html)]
    links += [("", u) for u in re.findall(r"https?://[^\s<>\"']+", plain)]
    body = plain or re.sub(r"\s+", " ", _TAG.sub(" ", _STYLE.sub(" ", html)))
    try:
        received = parsedate_to_datetime(msg["Date"]).timestamp() if msg["Date"] else internal_date
    except (TypeError, ValueError):
        received = internal_date
    return MailMessage(sender=_decode(msg["From"]), subject=_decode(msg["Subject"]), received=received or internal_date, body=body, links=links)


class ImapReader(MailReader):
    name = "imap"

    def __init__(self, address: str, app_password: str, llm=None, host: str = HOST, poll_seconds: float = 6.0, folder=None) -> None:  # noqa: ANN001
        super().__init__(llm, poll_seconds)
        self.address, self._pw, self.host, self.folder = address, app_password, host, folder
        register_secret(app_password)

    def _connect(self) -> imaplib.IMAP4_SSL:
        try:
            c = imaplib.IMAP4_SSL(self.host, timeout=30)
            c.login(self.address, self._pw)
            self._flag(expired=False)
            return c
        except imaplib.IMAP4.error as e:
            self._flag(expired=True)
            raise MailError("Gmail refused the sign-in: check GMAIL_ADDRESS and the 16-letter app password, and that IMAP is switched on in Gmail") from e
        except OSError as e:
            raise MailError(f"could not reach Gmail ({type(e).__name__})") from e

    def _flag(self, expired: bool) -> None:
        """Remember that the app password stopped working (the Edit-user page then says so), and clear it again once it works."""
        if self.folder is not None:
            from app.teach.mailbox import clear_expired, mark_expired
            (mark_expired if expired else clear_expired)(self.folder)

    def _fetch_sync(self, since: float) -> list[MailMessage]:
        c = self._connect()
        out: list[MailMessage] = []
        try:
            day = (datetime.fromtimestamp(since, timezone.utc) - timedelta(days=1)).strftime("%d-%b-%Y")  # IMAP SINCE has day precision: filter exactly below
            for folder in FOLDERS:
                try:
                    if c.select(folder, readonly=True)[0] != "OK":  # read-only: nothing is marked as read
                        continue
                    typ, data = c.search(None, "SINCE", day)
                    ids = (data[0] or b"").split()[-MAX_PER_FOLDER:] if typ == "OK" else []
                    for i in reversed(ids):
                        typ, parts = c.fetch(i, "(INTERNALDATE BODY.PEEK[])")
                        if typ != "OK" or not parts or not isinstance(parts[0], tuple):
                            continue
                        meta = parts[0][0].decode("latin-1", "replace")
                        m = re.search(r'INTERNALDATE "([^"]+)"', meta)
                        try:
                            internal = imaplib.Internaldate2tuple(f'INTERNALDATE "{m.group(1)}"'.encode()) if m else None
                            ts = datetime(*internal[:6], tzinfo=timezone.utc).timestamp() if internal else 0.0
                        except Exception:  # noqa: BLE001
                            ts = 0.0
                        msg = parse(parts[0][1], ts)
                        if msg.received >= since:
                            out.append(msg)
                except imaplib.IMAP4.error:
                    continue  # a folder that does not exist (another language / not Gmail)
        finally:
            try:
                c.logout()
            except Exception:  # noqa: BLE001
                pass
        return sorted(out, key=lambda m: m.received, reverse=True)

    async def fetch(self, hint: str, since: float) -> list[MailMessage]:
        return await asyncio.to_thread(self._fetch_sync, since)

    async def status(self) -> str:
        try:
            await asyncio.to_thread(lambda: self._connect().logout())
            return "connected"
        except MailError:
            return "expired"  # wrong / revoked app password: needs the user's attention, like an expired session
