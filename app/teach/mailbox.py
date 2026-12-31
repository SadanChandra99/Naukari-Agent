"""Email verification for company-site sign-ups, through the user's own Gmail in the browser.

One-time: `connect_gmail` opens a visible window; the user signs in to Gmail themselves (the password is typed by the user, never stored by us);
the browser session (cookies) is saved in the user's folder (`gmail_state.json`, chmod 600). Later, when a company site says "verify your email",
`find_verification_link` opens Gmail in a NEW TAB with that session, opens the newest verification email and returns its verify link.
Read-only: nothing is sent, deleted, moved or marked."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

from playwright.async_api import Browser, async_playwright

from app.naukri.browser import launch_browser

log = logging.getLogger(__name__)
INBOX = "https://mail.google.com/mail/u/0/"
VERIFY_TEXT = re.compile(r"verify|confirm|activate|validate|complete (your )?(registration|sign.?up)|click (here|the link)", re.I)
VERIFY_HREF = re.compile(r"verif|confirm|activat|validate|token=|code=|registration|signup|sign-up|account", re.I)
BAD_HREF = re.compile(r"unsubscribe|privacy|terms|support\.google|mailto:|accounts\.google|/help|facebook|twitter|linkedin\.com/(company|feed)", re.I)


def state_path(folder: str | Path) -> Path:
    return Path(folder) / "gmail_state.json"


def is_connected(folder: str | Path) -> bool:
    return state_path(folder).exists()


def _expired_path(folder: str | Path) -> Path:
    return Path(folder) / "gmail_expired"


def mark_expired(folder: str | Path) -> None:
    """The saved session no longer opens Gmail (Google signed it out): the Edit-user page then asks to connect again."""
    with contextlib.suppress(OSError):
        _expired_path(folder).write_text("1")


def clear_expired(folder: str | Path) -> None:
    with contextlib.suppress(OSError):
        _expired_path(folder).unlink()


def gmail_status(folder: str | Path) -> str:
    """'not_connected' | 'connected' | 'expired'"""
    if not is_connected(folder):
        return "not_connected"
    return "expired" if _expired_path(folder).exists() else "connected"


async def connect_gmail(folder: str | Path, notify) -> bool:
    """Visible window: wait (up to 10 min) until the user's inbox is showing, then save the session."""
    async with async_playwright() as pw:
        browser = await launch_browser(pw, headless=False, args=["--disable-blink-features=AutomationControlled"])
        ctx = await browser.new_context(viewport=None)
        page = await ctx.new_page()
        await page.goto(INBOX)
        notify("Sign in to Gmail in the window that opened (the account the company sites send verification emails to). It closes by itself when your inbox shows.")
        ok = False
        deadline = time.monotonic() + 600
        while time.monotonic() < deadline:
            try:
                if "mail.google.com/mail" in page.url and await page.locator("div[role='main'], input[aria-label*='Search' i]").count():
                    ok = True
                    break
            except Exception:  # noqa: BLE001 - navigating
                pass
            if not ctx.pages:
                break
            await asyncio.sleep(1.5)
        if ok:
            clear_expired(folder)
            p = state_path(folder)
            await ctx.storage_state(path=str(p))
            os.chmod(p, 0o600)
        await browser.close()
        return ok


def pick_link(links: list[tuple[str, str]]) -> str:
    """links = [(visible text, href)]. The verify/confirm/activate link, never unsubscribe / policy / help links."""
    good = [(t, h) for t, h in links if h.startswith("http") and not BAD_HREF.search(h)]
    for t, h in good:
        if VERIFY_TEXT.search(t):
            return h
    for _t, h in good:
        if VERIFY_HREF.search(h):
            return h
    return ""


async def find_verification_link(browser: Browser, folder: str | Path, wait_s: int = 120, hint: str = "") -> str:
    """Open Gmail in a new tab (own context, the saved session), poll for the newest verification mail, return its link ('' if none came)."""
    sp = state_path(folder)
    if not sp.exists():
        return ""
    ctx = await browser.new_context(storage_state=str(sp))
    try:
        tab = await ctx.new_page()
        query = f"in:anywhere newer_than:1d (verify OR confirm OR activate OR verification){(' ' + hint) if hint else ''}"
        deadline = time.monotonic() + wait_s
        while True:
            await tab.goto(f"{INBOX}#search/{quote(query)}", wait_until="domcontentloaded")
            try:
                await tab.wait_for_selector("tr.zA", timeout=15000)
            except Exception:  # noqa: BLE001 - nothing yet
                if "accounts.google.com" in tab.url:
                    log.warning("the saved Gmail session expired: connect Gmail again")
                    return ""
            else:
                await tab.locator("tr.zA").first.click()
                await tab.wait_for_selector("div.a3s", timeout=15000)
                links = await tab.eval_on_selector_all("div.a3s a[href]", "els => els.map(e => [(e.innerText || '').trim(), e.href])")
                if link := pick_link([(t, h) for t, h in links]):
                    return link
            if time.monotonic() >= deadline:
                return ""
            await asyncio.sleep(12)
    finally:
        await ctx.close()
