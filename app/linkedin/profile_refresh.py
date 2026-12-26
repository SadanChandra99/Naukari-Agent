"""Optional (per user, `li_update_profile`): make the LinkedIn profile show as freshly edited, the same way the Naukri refresh does.

It re-saves the user's OWN current headline with a trailing '.' added or removed. No other field is touched, nothing new is written, the
'notify network' option is never switched on, and only 'Edit intro' and 'Save' can be clicked (guard.li_edit_click)."""
from __future__ import annotations

import logging
import re

from playwright.async_api import Page

from app.config import BrowserCfg
from app.linkedin.guard import li_edit_click, li_edit_headline
from app.linkedin.session import dump_debug, li_goto

log = logging.getLogger(__name__)
PROFILE_URL = "https://www.linkedin.com/in/me/"
MAX_HEADLINE = 220
EDIT_INTRO = ["button[aria-label='Edit intro']", "a[aria-label='Edit intro']", "a[href*='/edit/intro']", "button:has-text('Edit intro')"]
DIALOG = ["dialog[open]", "div[role='dialog']"]
HEADLINE_BOX = ["input[id*='headline' i]", "input[aria-label*='Headline' i]", "textarea[aria-label*='Headline' i]", "textarea[id*='headline' i]"]


def toggled(headline: str) -> str:
    """The same words, with a trailing '.' added or removed (never longer than LinkedIn's limit)."""
    h = headline.strip()
    if h.endswith("."):
        return h.rstrip(".")
    return h + "." if len(h) < MAX_HEADLINE else h


async def _first(page: Page, css_list: list[str], timeout: int = 6000):
    for css in css_list:
        try:
            loc = page.locator(css).first
            await loc.wait_for(state="visible", timeout=timeout if css == css_list[0] else 1500)
            return loc
        except Exception:  # noqa: BLE001
            continue
    return None


async def refresh_headline(page: Page, cfg: BrowserCfg) -> str:
    await li_goto(page, PROFILE_URL, cfg)
    edit = await _first(page, EDIT_INTRO)
    if edit is None:
        await dump_debug(page, "profile-no-edit")
        return "skipped: 'Edit intro' not found"
    await li_edit_click(cfg, edit)
    dialog = await _first(page, DIALOG)
    box = None
    if dialog is not None:
        for cand in [dialog.get_by_label(re.compile(r"^\s*Headline", re.I)).first, *(dialog.locator(css).first for css in HEADLINE_BOX)]:
            try:
                await cand.wait_for(state="visible", timeout=3000)
                box = cand
                break
            except Exception:  # noqa: BLE001
                continue
    if box is None:
        await dump_debug(page, "profile-no-headline")
        return "skipped: headline box not found"
    current = (await box.input_value()).strip()
    if not current:
        return "skipped: headline is empty (nothing to refresh)"
    new = toggled(current)
    if new == current:
        return "skipped: headline is at the length limit"
    await li_edit_headline(box, new)
    save = await _first(page, ["dialog[open] button:has-text('Save')", "div[role='dialog'] button:has-text('Save')"], 4000)
    if save is None:
        await dump_debug(page, "profile-no-save")
        return "skipped: Save button not found"
    await li_edit_click(cfg, save)
    try:
        await page.locator("dialog[open], div[role='dialog']").first.wait_for(state="hidden", timeout=8000)
    except Exception:  # noqa: BLE001
        await dump_debug(page, "profile-not-saved")
        return "failed: the edit dialog stayed open after Save"
    return "done"
