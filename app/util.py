"""Small shared helpers: text normalisation, retry/backoff, human-like delays."""
from __future__ import annotations

import asyncio
import logging
import random
import re
from typing import Awaitable, Callable, TypeVar

log = logging.getLogger(__name__)
T = TypeVar("T")


def norm(text: str | None) -> str:
    """Lowercase, strip punctuation (keeps + # . for c++, c#, node.js), collapse spaces."""
    if not text:
        return ""
    t = re.sub(r"[^a-z0-9+#.]+", " ", text.lower())
    return " ".join(tok.strip(".") for tok in t.split() if tok.strip("."))


def contains_term(text_norm: str, term_norm: str) -> bool:
    """Whole-word containment on already-normalised strings."""
    return bool(term_norm) and f" {term_norm} " in f" {text_norm} "


_NOT_A_TITLE = re.compile(r"walk[\s-]*in|face[\s-]*to[\s-]*face|\binterview\b|\|\||\bhiring\b|\burgent\b|\bopenings?\b|\b\d{1,2}\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)", re.I)


def clean_job_title(raw: str) -> str:
    """A usable search keyword from a string that may be a whole listing title: first segment before '|', no ads/dates. '' when it is not a title."""
    t = re.sub(r"\s+", " ", (raw or "").split("|")[0]).strip(" -,;")
    if not t or len(t) > 60 or len(t.split()) > 7 or _NOT_A_TITLE.search(raw or ""):
        return ""
    return t


def to_float(s: str | None) -> float | None:
    try:
        return float(str(s).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def rotate_text(variants: list[str], idx: int, base: str = "") -> str | None:
    """Pick the next harmless variation.

    >=2 variants: cycle through them. 1 variant (or just `base`): alternate the text with/without a
    trailing period, which is enough to register as an edit without changing meaning.
    """
    clean = [v.strip() for v in variants if v and v.strip()]
    if len(clean) >= 2:
        return clean[idx % len(clean)]
    text = (clean[0] if clean else base).strip()
    if not text:
        return None
    stripped = text.rstrip(".")
    return stripped + "." if idx % 2 else stripped


async def retry_async(
    fn: Callable[[], Awaitable[T]],
    *,
    retries: int = 3,
    base: float = 2.0,
    max_delay: float = 60.0,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
    no_retry: tuple[type[BaseException], ...] = (),
    label: str = "operation",
) -> T:
    """Run `fn` with exponential backoff + jitter. `no_retry` exceptions propagate immediately."""
    attempt = 0
    while True:
        try:
            return await fn()
        except no_retry:
            raise
        except retry_on as e:
            attempt += 1
            if attempt > retries:
                raise
            delay = min(max_delay, base * 2 ** (attempt - 1)) * random.uniform(0.8, 1.2)
            log.warning("%s failed (%s: %s); retry %d/%d in %.1fs", label, type(e).__name__, e, attempt, retries, delay)
            await asyncio.sleep(delay)


def resume_payload(path: str, person_name: str = "") -> dict:
    """Playwright set_input_files payload: the file's bytes under a professional name (recruiters see the file
    name, so 'me.pdf' becomes 'Chenna_Sadan_Chandra_Resume.pdf')."""
    import mimetypes
    import re as _re
    from pathlib import Path
    p = Path(path).expanduser()
    base = _re.sub(r"[^A-Za-z0-9]+", "_", person_name).strip("_")
    name = f"{base}_Resume{p.suffix}" if base else p.name
    return {"name": name, "mimeType": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
            "buffer": p.read_bytes()}


async def human_sleep(lo: float, hi: float) -> None:
    await asyncio.sleep(random.uniform(lo, max(lo, hi)))
