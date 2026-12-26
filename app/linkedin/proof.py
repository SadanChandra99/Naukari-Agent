"""Evidence that an application really went through: a screenshot of the confirmation page and the confirmation sentence itself."""
from __future__ import annotations

import logging
import re
from pathlib import Path

from playwright.async_api import Page

log = logging.getLogger(__name__)
CONFIRM_RX = re.compile(r"[^.\n]{0,60}(thank(s| you)|application (has been |was |is )?(submitted|received|sent|complete)|successfully (applied|submitted)|"
                        r"we('| ha)ve received|you('| ha)ve (successfully )?applied)[^.\n]{0,80}", re.I)


async def save_proof(page: Page | None, folder: Path | None, job_id: str) -> str:
    """'confirmation: "<sentence>" | screenshot: <path>' (either part may be missing). Never raises: proof must not turn a success into a failure."""
    if page is None or page.is_closed():
        return ""
    parts: list[str] = []
    try:
        text = await page.inner_text("body", timeout=3000)
        if m := CONFIRM_RX.search(text):
            parts.append(f'confirmation: "{re.sub(chr(10), " ", m.group(0)).strip()[:140]}"')
    except Exception:  # noqa: BLE001
        pass
    if folder is not None:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            shot = folder / f"{re.sub(r'[^A-Za-z0-9_-]+', '_', job_id)}.png"
            await page.screenshot(path=str(shot))
            parts.append(f"screenshot: {shot}")
        except Exception as e:  # noqa: BLE001
            log.info("could not save the proof screenshot: %s", type(e).__name__)
    return " | ".join(parts)
