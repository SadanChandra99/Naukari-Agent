"""Session reuse, login, and CAPTCHA/OTP handling."""
from __future__ import annotations

import logging

from app.config import Settings
from app.errors import ChallengeRequired
from app.naukri.browser import NaukriSession, exists, find, goto, human_pause, human_type
from app.notify import Notifier

log = logging.getLogger(__name__)

HOME_URL = "https://www.naukri.com/mnjuser/homepage"
LOGIN_URL = "https://www.naukri.com/nlogin/login"


async def is_logged_in(session: NaukriSession, timeout_ms: int = 6000) -> bool:
    page = session.page
    if "nlogin" in page.url:
        return False
    return await exists(page, "logged_in_marker", timeout_ms)


async def ensure_login(session: NaukriSession, settings: Settings, notifier: Notifier) -> None:
    """Reuse the saved session; otherwise log in. Pauses/notifies on CAPTCHA or OTP."""
    page, cfg = session.page, settings.browser
    await goto(page, HOME_URL, cfg)
    if await is_logged_in(session):
        log.info("session reused", extra={"ctx": {"profile": session.profile.name}})
        return

    log.info("session missing/expired; logging in", extra={"ctx": {"profile": session.profile.name}})
    email, password = settings.credentials(session.profile)  # password is never logged
    await goto(page, LOGIN_URL, cfg)

    user_box = await find(page, "login_username", 10000)
    pass_box = await find(page, "login_password", 3000)
    submit = await find(page, "login_submit", 3000)
    if not (user_box and pass_box and submit):
        raise ChallengeRequired("login form not found (selectors outdated or a challenge page is showing)")
    await human_type(cfg, user_box, email)
    await human_type(cfg, pass_box, password)
    await submit.click()
    await human_pause(cfg, 2)

    if await is_logged_in(session, 10000):
        await session.save_state()
        log.info("login successful")
        return

    if await exists(page, "captcha") or await exists(page, "otp"):
        await _handle_challenge(session, settings, notifier)
        return
    raise ChallengeRequired("login did not complete (wrong credentials or unknown challenge)")


async def _handle_challenge(session: NaukriSession, settings: Settings, notifier: Notifier) -> None:
    name, cfg = session.profile.name, settings.browser
    if cfg.headless:
        await notifier.notify("challenge", f"CAPTCHA/OTP needed for profile '{name}'",
                              "Run once in headed mode (APP_ENV=local, HEADLESS=false) to solve it; "
                              "the session cookies are then reused.")
        raise ChallengeRequired(f"CAPTCHA/OTP required for '{name}' (headless: cannot solve)")

    await notifier.notify("challenge", f"CAPTCHA/OTP needed for '{name}'",
                          f"Solve it in the browser window within {cfg.manual_challenge_wait_seconds}s.")
    log.warning("waiting for manual CAPTCHA/OTP solution (%ss)", cfg.manual_challenge_wait_seconds)
    if await exists(session.page, "logged_in_marker", cfg.manual_challenge_wait_seconds * 1000):
        await session.save_state()
        log.info("challenge solved manually; session saved")
        return
    raise ChallengeRequired("manual challenge was not solved in time")
