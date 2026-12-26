"""LinkedIn browser session + navigation + login. Reuses the Naukri Playwright session class with its own cookie file."""
from __future__ import annotations

import asyncio
import logging
import random
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import Page

from app.config import BrowserCfg, ProfileCfg, Settings
from app.errors import BlockedError, ChallengeRequired, RateLimited
from app.linkedin import selectors as _sel  # noqa: F401  (registers the li_* selectors)
from app.linkedin.guard import li_click
from app.naukri.browser import NaukriSession, exists, find, human_pause, human_type
from app.notify import Notifier

log = logging.getLogger(__name__)
FEED_URL = "https://www.linkedin.com/feed/"
LOGIN_URL = "https://www.linkedin.com/login"
JOBS_URL = "https://www.linkedin.com/jobs/"
_LOGGED_OUT = ("/login", "/uas/", "/authwall", "/checkpoint", "/signup")


class LinkedInSession(NaukriSession):
    """Same browser/context handling, but cookies live in data/sessions/<user>/linkedin_state.json (never mixed with Naukri's)."""

    def __init__(self, settings: Settings, profile: ProfileCfg) -> None:
        super().__init__(settings, profile)
        self.state_path = settings.linkedin_session_path(profile)


async def li_goto(page: Page, url: str, cfg: BrowserCfg) -> None:
    """Navigate; LinkedIn answers bots with HTTP 429 -> RateLimited (short pause), 999/403 -> BlockedError (long pause); never retried here."""
    resp = await page.goto(url, wait_until="domcontentloaded")
    if resp is not None and resp.status == 429:
        raise RateLimited("LinkedIn answered HTTP 429 (too many requests); pausing 30 min, then it resumes at a slower pace")
    if resp is not None and resp.status in (999, 403):
        raise BlockedError(f"LinkedIn answered HTTP {resp.status}")
    settle = min(2.0, max(0.0, cfg.delay_max_seconds))  # the SPA renders after domcontentloaded; scaled by the configured pacing
    await asyncio.sleep(random.uniform(settle * 0.4, settle * 0.7))
    on_job_page = "/jobs/" in page.url  # job text can mention 'unusual activity'; only a real notice page (checkpoint / restricted) counts there
    if ("/checkpoint/lg/" in page.url or "/restricted" in page.url or (not on_job_page and await exists(page, "li_restricted"))):
        await dump_debug(page, "restricted")
        raise BlockedError("LinkedIn says the account has unusual activity / is restricted")
    await human_pause(cfg)


DEBUG_DIR = Path("data/debug")


def set_debug_dir(path: str | Path) -> None:
    global DEBUG_DIR
    DEBUG_DIR = Path(path)


KEEP_SNAPSHOTS = 12  # newest pages kept (a snapshot is ~6 MB of HTML); older ones are deleted so a loop can never fill the disk


def _prune_debug(folder: Path) -> None:
    pages = sorted(folder.glob("linkedin-*.html"), key=lambda f: f.stat().st_mtime) if folder.exists() else []
    for html in pages[:-KEEP_SNAPSHOTS]:
        html.unlink(missing_ok=True)
        html.with_suffix(".png").unlink(missing_ok=True)


async def dump_debug(page: Page, label: str) -> str:
    """When a step cannot find what it expects, keep a screenshot + the page's HTML so the selector can be fixed (data/debug/linkedin-*).
    It stays on this computer. It can contain what the page shows (e.g. your name), so look before sharing it."""
    try:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        stem = DEBUG_DIR / f"linkedin-{label}-{int(time.time())}"
        await page.screenshot(path=str(stem.with_suffix(".png")))
        stem.with_suffix(".html").write_text(await page.content(), encoding="utf-8")
        log.warning("saved a snapshot of the LinkedIn page for debugging: %s.(png|html)", stem)
        _prune_debug(DEBUG_DIR)
        return str(stem)
    except Exception:  # noqa: BLE001 - diagnostics must never break a run
        return ""


def url_is_logged_out(url: str) -> bool:
    return any(x in url for x in _LOGGED_OUT)


async def has_session_cookie(page: Page) -> bool:
    try:
        return any(c["name"] == "li_at" and c.get("value") for c in await page.context.cookies("https://www.linkedin.com"))
    except Exception:  # noqa: BLE001
        return False


async def is_logged_in(page: Page, timeout_ms: int = 6000, wait_for_redirect: bool = False) -> bool:
    """Signed in = a normal LinkedIn URL AND the signed-in navigation bar. With wait_for_redirect (right after submitting the login
    form) keep polling until the page has left /login; otherwise a logged-out URL is an immediate no."""
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        # LinkedIn serves public (guest) pages at /jobs and /feed too, so a page alone proves nothing: the session cookie must exist.
        if not url_is_logged_out(page.url) and await has_session_cookie(page):
            if await exists(page, "li_logged_in_marker", max(0, int((deadline - time.monotonic()) * 1000)) if wait_for_redirect else timeout_ms):
                return True
            # LinkedIn renames its nav markup often. A signed-in area URL without any login form on it is also a signed-in page.
            path = urlparse(page.url).path
            return path.startswith(("/feed", "/jobs", "/mynetwork", "/in/", "/messaging", "/notifications")) and not await exists(page, "li_login_form")
        if not wait_for_redirect or time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.4)


async def ensure_login(session: LinkedInSession, settings: Settings, notifier: Notifier) -> None:
    """Reuse the saved session, else sign in with the user's own credentials. Any security check (CAPTCHA, PIN, 2-step, "verify it's you")
    is handed to the human: headed mode waits for them to finish in the window, headless stops and notifies. Never retried in a loop
    (repeated failed logins get accounts locked) and never bypassed."""
    page, cfg, name = session.page, settings.browser, session.profile.name
    await li_goto(page, FEED_URL, cfg)
    if await is_logged_in(page):
        log.info("linkedin session reused", extra={"ctx": {"profile": name}})
        return
    email, password = settings.linkedin_credentials(session.profile)  # raises ConfigError with a clear message when missing
    await li_goto(page, LOGIN_URL, cfg)
    user_box, pass_box, submit = (await find(page, "li_login_username", 10000), await find(page, "li_login_password", 3000),
                                  await find(page, "li_login_submit", 3000))
    if not (user_box and pass_box and submit):
        if await exists(page, "li_challenge"):
            return await _challenge(session, settings, notifier)
        snap = await dump_debug(page, "login")
        raise ChallengeRequired("LinkedIn login form not found (LinkedIn changed its page, or a security page is showing)" + (f"; a snapshot was saved: {snap}.png" if snap else ""))
    await human_type(cfg, user_box, email)
    await human_type(cfg, pass_box, password)
    await li_click(cfg, submit)
    await human_pause(cfg, 2)
    if await is_logged_in(page, 12000, wait_for_redirect=True):
        await session.save_state()
        log.info("linkedin login successful", extra={"ctx": {"profile": name}})
        return
    if "/checkpoint" in page.url or await exists(page, "li_challenge"):
        return await _challenge(session, settings, notifier)
    if err := await find(page, "li_login_error", 1500):
        raise ChallengeRequired(f"LinkedIn rejected the login: {(await err.inner_text()).strip()[:120]}")
    snap = await dump_debug(page, "login-result")
    raise ChallengeRequired("LinkedIn login did not complete (wrong credentials or an unknown challenge)" + (f"; a snapshot was saved: {snap}.png" if snap else ""))


async def _challenge(session: LinkedInSession, settings: Settings, notifier: Notifier) -> None:
    name, cfg = session.profile.name, settings.browser
    if cfg.headless:
        await notifier.notify("challenge", f"LinkedIn security check for '{name}'",
                              "Run once headed (APP_ENV=local, HEADLESS=false) and finish the check in the browser; the session is then reused.")
        raise ChallengeRequired(f"LinkedIn security check for '{name}' (headless: needs a human)")
    await notifier.notify("challenge", f"LinkedIn security check for '{name}'",
                          f"Finish it in the browser window within {cfg.manual_challenge_wait_seconds}s.")
    log.warning("waiting for the LinkedIn security check to be completed by a person (%ss)", cfg.manual_challenge_wait_seconds)
    if await exists(session.page, "li_logged_in_marker", cfg.manual_challenge_wait_seconds * 1000) and not url_is_logged_out(session.page.url):
        await session.save_state()
        return
    raise ChallengeRequired("the LinkedIn security check was not completed in time")
