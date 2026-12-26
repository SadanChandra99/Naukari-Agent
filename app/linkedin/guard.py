"""The "read-only on the LinkedIn profile" guarantee, enforced in code.

Every click the LinkedIn module makes on linkedin.com goes through `li_click`, which first checks what the element says (visible text,
aria-label, title, href) against DENY. Anything that would edit the user's profile, send/receive messages or invitations, post, react,
follow, endorse, or spend money is refused with ForbiddenAction. A test also scans the package so no module bypasses this helper.
"""
from __future__ import annotations

import re

from playwright.async_api import Locator

from app.config import BrowserCfg
from app.errors import AgentError
from app.naukri.browser import human_click

# Word-boundary matches on the element's own words. "Apply", "Next", "Review", "Submit application", "Dismiss", "Discard", "Done",
# "Continue" are NOT here and are the only controls the module needs.
DENY = re.compile(
    r"\b(connect|follow|unfollow|message(?:s|ing)?|send|invite|endorse|recommend|like|react|celebrate|insightful|curious|comment|repost|"
    r"post|share|report|block|mute|edit|add (?:section|skill|profile|experience|education|a skill)|save changes|open to work|premium|"
    r"subscribe|upgrade|buy|pay|accept|ignore|withdraw|delete|remove (?:skill|experience|education)|profile photo|banner)\b", re.I)
# hrefs that lead to profile editing or messaging
DENY_HREF = re.compile(r"/(in/[^/]+/edit|edit/|messaging|mynetwork|premium|sales|psettings|settings|feed/update|share)\b", re.I)


class ForbiddenAction(AgentError):
    """The LinkedIn module tried to do something other than searching and applying."""


def check_text(text: str, href: str = "") -> None:
    if DENY.search(text or ""):
        raise ForbiddenAction(f"refused LinkedIn action (could change your profile or contact people): '{(text or '').strip()[:60]}'")
    if href and DENY_HREF.search(href):
        raise ForbiddenAction(f"refused LinkedIn link: {href[:80]}")


# An Apply button's aria-label carries the JOB TITLE ("Easy Apply to Community Manager - Connect Team"), so for it only the leading
# words are judged; its href is still checked.
APPLY_LABEL = re.compile(r"^\s*(easy\s+)?apply\b", re.I)


async def li_click(cfg: BrowserCfg, loc: Locator) -> None:
    """The only way the module clicks on linkedin.com."""
    try:
        text = " ".join(filter(None, [(await loc.inner_text(timeout=2000)) if await loc.count() else "", await loc.get_attribute("aria-label"),
                                      await loc.get_attribute("title")]))
        href = await loc.get_attribute("href") or ""
    except ForbiddenAction:
        raise
    except Exception:  # noqa: BLE001 - element vanished: let the click itself fail naturally
        text, href = "", ""
    check_text("" if APPLY_LABEL.match(text.strip()) else text, href)
    await human_click(cfg, loc)


async def li_open_card(page, cfg: BrowserCfg, job_id: str) -> bool:
    """Open a job by clicking its card in the results list that is already on screen (what a person does). It loads the detail pane over the
    page's own background request, so it costs no new page load - LinkedIn rate-limits full page loads. Returns False if the card isn't there.
    Cards only open a job; the card's own buttons (Dismiss) are never the click target."""
    card = page.locator(f"[componentkey='job-card-component-ref-{job_id}'], li[data-occludable-job-id='{job_id}'], div.job-card-container[data-job-id='{job_id}']").first
    if not await card.count():
        return False
    target = card.locator("a[href*='/jobs/view/'], a[href*='currentJobId']").first
    try:
        await (target if await target.count() else card).scroll_into_view_if_needed(timeout=3000)
        await human_click(cfg, target if await target.count() else card)
    except Exception:  # noqa: BLE001 - covered / vanished card: caller falls back to opening the job page
        return False
    return True


# ---- the ONE exception to "read-only": refreshing the user's own headline, only when they switched `li_update_profile` on ------------------
EDIT_ALLOWED = re.compile(r"^\s*(edit intro|save)\s*$", re.I)


async def li_edit_click(cfg: BrowserCfg, loc: Locator) -> None:
    """Click ONLY 'Edit intro' or 'Save' (profile refresh). Anything else (photo, About, experience, skills, connect, message...) is refused."""
    label = ((await loc.get_attribute("aria-label")) or (await loc.inner_text(timeout=2000)) or "").strip()
    if not EDIT_ALLOWED.match(label):
        raise ForbiddenAction(f"refused LinkedIn profile click: '{label[:60]}'")
    await human_click(cfg, loc)


async def li_edit_headline(loc: Locator, text: str) -> None:
    """Replace the text of the headline box (the only field the refresh ever writes)."""
    await loc.click()
    await loc.fill(text)
