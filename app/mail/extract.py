"""Pure text extraction from verification emails: no network, no browser, no LLM. Regex first, so it costs no AI calls."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlparse

VERIFY_TEXT = re.compile(r"verify|confirm|activate|validate|complete (your )?(registration|sign.?up)|click (here|the link)", re.I)
VERIFY_HREF = re.compile(r"verif|confirm|activat|validate|token=|code=|registration|signup|sign-up|account", re.I)
BAD_HREF = re.compile(r"unsubscribe|privacy|terms|support\.google|mailto:|accounts\.google|/help|facebook|twitter|linkedin\.com/(company|feed)", re.I)

_KEYWORD = r"(?:one[- ]?time (?:password|passcode|code|pin)|verification code|security code|confirmation code|login code|sign[- ]?in code|passcode|otp|code|pin)"
# "Your code is 123456", "code: 123456", "OTP - 4821", "verification code 123 456" (spaces / dashes between digit groups)
_NEAR = re.compile(_KEYWORD + r"[^0-9A-Za-z\n]{0,6}(?:is|:|-|=)?[^0-9A-Za-z\n]{0,6}\b((?:\d[ -]?){3,7}\d)\b", re.I)
_NEAR_ALNUM = re.compile(_KEYWORD + r"[^0-9A-Za-z\n]{0,6}(?:is|:|-|=)?[^0-9A-Za-z\n]{0,6}\b([A-Z0-9]{5,8})\b")
_GOOGLE_STYLE = re.compile(r"\b[A-Z]-(\d{6})\b")
_STANDALONE = re.compile(r"(?<![\w.@/:#$+-])(\d{6})(?![\w.@/-])")  # without a code word nearby only a lone 6-digit number counts (not years, dates, orders)
_YEAR = re.compile(r"^(19|20)\d{2}$")
OTP_PAGE_RX = re.compile(r"enter (the |your )?(otp|one[- ]time|verification|security|confirmation|6-digit|four-digit|4-digit|\d-digit) ?(code|password|passcode)?|"
                         r"(otp|verification code|security code|one[- ]time (password|passcode|code))|we('| ha)ve sent (you )?(an? )?(code|otp)|"
                         r"code (was|has been) sent|sent (a|the) (code|otp)", re.I)
NOT_OTP_FIELD = re.compile(r"zip|postal|pin ?code|promo|coupon|referral|country code|area code|source code|discount|voucher|gift|invite|security question", re.I)
OTP_FIELD = re.compile(r"\botp\b|one[- ]?time|verification code|security code|confirmation code|passcode|sms code|email code|\bcode\b|\bpin\b", re.I)


def extract_otp(subject: str, body: str) -> str:
    """The one-time code in an email, or ''. Looks next to words like 'code' / 'OTP' first, then for a lone 4-8 digit number (never a year)."""
    text = f"{subject}\n{body}"[:4000]
    for rx in (_NEAR, _GOOGLE_STYLE):
        for m in rx.finditer(text):
            code = re.sub(r"[ -]", "", m.group(1))
            if 4 <= len(code) <= 8 and not _YEAR.match(code):
                return code
    for m in _NEAR_ALNUM.finditer(text):
        code = m.group(1)
        if re.search(r"\d", code) and re.search(r"[A-Z]", code):
            return code  # mixed letters and digits: a code, not a word
    for m in _STANDALONE.finditer(text):
        code = m.group(1)
        return code
    return ""


def pick_link(links: list[tuple[str, str]]) -> str:
    """links = [(visible text, href)]. The verify / confirm / activate link, never unsubscribe / policy / help links."""
    good = [(t, h) for t, h in links if h.startswith("http") and not BAD_HREF.search(h)]
    for t, h in good:
        if VERIFY_TEXT.search(t):
            return h
    for _t, h in good:
        if VERIFY_HREF.search(h):
            return h
    return ""


def sender_domain(sender: str) -> str:
    m = re.search(r"@([\w.-]+)", sender or "")
    return m.group(1).lower() if m else ""


def _label(host: str) -> str:
    """'jobs.acme.co.in' -> 'acme' (the part that names the company)."""
    parts = [p for p in host.lower().split(".") if p and p not in ("www", "jobs", "careers", "career", "apply", "login", "accounts")]
    skip = {"com", "co", "in", "org", "net", "io", "uk", "us", "edu", "gov", "ai"}
    parts = [p for p in parts if p not in skip]
    return parts[0] if parts else ""


@dataclass
class MailMessage:
    sender: str = ""
    subject: str = ""
    received: float = 0.0            # epoch seconds; 0 = unknown (the reader already filtered by time)
    body: str = ""                   # plain text (never logged)
    links: list[tuple[str, str]] = field(default_factory=list)


def relevance(msg: MailMessage, hint: str) -> int:
    """How likely this mail is from / about the site we are working on: +2 sender or link host names the company, +1 subject or body does.
    Every word of `hint` (the site's host and the company name) is a clue. Used to PREFER the right mail, not to require it."""
    score = 0
    words = {w for h in hint.split() for w in ({_label(h)} if "." in h else {h.lower()}) if len(w) >= 3}
    sd = sender_domain(msg.sender)
    hosts = [urlparse(h).hostname or "" for _t, h in msg.links]
    for w in words:
        if w in sd or any(w in h for h in hosts):
            score = max(score, 2)
        elif w in msg.subject.lower() or w in msg.body.lower()[:1500]:
            score = max(score, 1)
    return score
