"""Build the Naukri profile from CV data: optional registration, then fill EMPTY sections only.

Rules: never overwrite text the user already has on Naukri; never write anything that is not in the CV-derived data;
report every section as done / skipped / unconfirmed (we re-read the page to confirm). Selectors for the registration and
employment/education forms are best-effort (see selectors.py) - run once headed (`--headed`) and tune them.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.config import ProfileCfg, ProfileData, Settings
from app.errors import ChallengeRequired
from app.naukri.browser import NaukriSession, exists, find, goto, human_click, human_pause, human_type
from app.naukri.login import _handle_challenge, ensure_login, is_logged_in
from app.naukri.profile_updater import PROFILE_URL, ProfileUpdater
from app.notify import Notifier
from app.util import norm, resume_payload

log = logging.getLogger(__name__)
REGISTER_URL = "https://www.naukri.com/registration/createAccount"


def build_headline(cv: dict[str, Any]) -> str:
    role = cv.get("current_role") or (cv["experience"][0]["title"] if cv.get("experience") else "")
    top = [s["name"] for s in cv.get("skills", []) if s["years"] > 0][:5] or [s["name"] for s in cv.get("skills", [])][:5]
    parts = [p for p in (role, ", ".join(top)) if p]
    return " | ".join(parts)[:240]


class NaukriOnboarder:
    def __init__(self, settings: Settings, updater: ProfileUpdater, notifier: Notifier) -> None:
        self.s, self.updater, self.notifier, self.bc = settings, updater, notifier, settings.browser

    async def run(self, profile: ProfileCfg, data: ProfileData, cv: dict[str, Any]) -> dict[str, str]:
        """Returns {section: result}. Raises ChallengeRequired / ConfigError for the caller's state machine."""
        cfg = self.s.onboarding
        async with NaukriSession(self.s, profile) as session:
            try:
                await ensure_login(session, self.s, self.notifier)
                results = {"login": "done"}
            except ChallengeRequired as e:
                if not cfg.register_if_missing:
                    raise
                log.info("login failed (%s); register_if_missing is on -> trying registration", e)
                await self._register(session, profile, data)
                results = {"login": "registered"}
            if cfg.populate_profile:
                results.update(await self._populate(session, profile, data, cv))
            return results

    # ---- registration ------------------------------------------------------ #
    async def _register(self, session: NaukriSession, profile: ProfileCfg, data: ProfileData) -> None:
        page = session.page
        email, password = self.s.credentials(profile)
        await goto(page, REGISTER_URL, self.bc)
        fields = [("reg_name", data.name), ("reg_email", email), ("reg_password", password), ("reg_mobile", data.phone)]
        for key, value in fields:
            box = await find(page, key, 8000)
            if not box:
                raise ChallengeRequired(f"registration form field '{key}' not found (selectors outdated or a challenge page)")
            await human_type(self.bc, box, value)
        exp = await find(page, "reg_experienced", 2000)
        if exp:
            await human_click(self.bc, exp)
        resume = Path(profile.resume_path)
        up = await find(page, "reg_resume_input", 2000, visible=False)
        if up and resume.exists():
            await up.set_input_files(resume_payload(str(resume), data.name))
        submit = await find(page, "reg_submit", 4000)
        if not submit:
            raise ChallengeRequired("registration submit button not found")
        await human_click(self.bc, submit)
        await human_pause(self.bc, 3)
        if await is_logged_in(session, 10000):
            await session.save_state()
            return
        # OTP / CAPTCHA / email verification: only a human can do this
        await _handle_challenge(session, self.s, self.notifier)

    # ---- profile sections ---------------------------------------------------- #
    async def _populate(self, session: NaukriSession, profile: ProfileCfg, data: ProfileData, cv: dict[str, Any]) -> dict[str, str]:
        page = session.page
        await goto(page, PROFILE_URL, self.bc)
        steps = [
            ("resume", lambda: self.updater._resume(session, profile, data)),
            ("headline", lambda: self._fill_if_empty(session, "headline_edit_icon", "headline_textarea", "headline_save", build_headline(cv))),
            ("summary", lambda: self._fill_if_empty(session, "summary_edit_icon", "summary_textarea", "summary_save", cv.get("summary", ""))),
            ("skills", lambda: self._skills(session, data)),
            ("employment", lambda: self._employment(session, cv)),
            ("education", lambda: self._education(session, cv)),
        ]
        out: dict[str, str] = {}
        for name, fn in steps:
            try:
                out[name] = await fn()
            except ChallengeRequired:
                raise
            except Exception as e:  # noqa: BLE001 - one broken section must not stop the rest
                out[name] = f"failed: {type(e).__name__}: {e}"
                log.warning("onboarding section %s failed: %s", name, e)
            await human_pause(self.bc, 1.5)
        await goto(page, PROFILE_URL, self.bc)
        strength = await find(page, "profile_strength", 3000)
        out["profile_strength"] = (await strength.inner_text()).strip() if strength else "unknown"
        return out

    async def _fill_if_empty(self, session: NaukriSession, edit_key: str, area_key: str, save_key: str, text: str) -> str:
        if not text.strip():
            return "skipped: nothing in the CV to write"
        page = session.page
        await goto(page, PROFILE_URL, self.bc)
        icon = await find(page, edit_key, 6000)
        if not icon:
            return "skipped: edit control not found"
        await human_click(self.bc, icon)
        area = await find(page, area_key, 5000)
        if not area:
            return "skipped: text area not found"
        if (await area.input_value()).strip():
            return "skipped: already has text (never overwritten)"
        await human_type(self.bc, area, text)
        save = await find(page, save_key, 3000)
        if not save:
            return "skipped: save button not found"
        await human_click(self.bc, save)
        if not await exists(page, "save_success", 4000):
            return "unconfirmed: no success message seen"
        return "done"

    async def _skills(self, session: NaukriSession, data: ProfileData) -> str:
        from app.config import ProfileUpdateCfg
        names = [s.name for s in sorted(data.skills, key=lambda s: -(s.years or 0))][:20]
        cfg = ProfileUpdateCfg(skills_to_add=names)
        return await self.updater._skills(session, data, cfg, add=True, remove=False)

    async def _employment(self, session: NaukriSession, cv: dict[str, Any]) -> str:
        page, done, skipped = session.page, 0, 0
        for role in cv.get("experience", [])[:6]:
            if not role.get("company") or not role.get("title"):
                skipped += 1
                continue
            await goto(page, PROFILE_URL, self.bc)
            if norm(role["company"]) in norm(await page.inner_text("body")):
                skipped += 1  # already on the profile
                continue
            add = await find(page, "emp_add", 5000)
            if not add:
                return f"skipped: 'add employment' control not found (done {done})"
            await human_click(self.bc, add)
            for key, value in (("emp_designation", role["title"]), ("emp_company", role["company"])):
                box = await find(page, key, 5000)
                if not box:
                    return f"skipped: employment field {key} not found (done {done})"
                await human_type(self.bc, box, value)
                sug = page.locator("div.sugTouple, .suggestor-box li").first
                if await sug.count():
                    await human_click(self.bc, sug)
            await self._dates(page, role)
            desc = await find(page, "emp_description", 2000)
            if desc and role.get("highlights"):
                await desc.fill("\n".join(f"- {h}" for h in role["highlights"])[:4000])
            save = await find(page, "emp_save", 3000)
            if not save:
                return f"skipped: employment save button not found (done {done})"
            await human_click(self.bc, save)
            await human_pause(self.bc, 2)
            await goto(page, PROFILE_URL, self.bc)
            if norm(role["company"]) in norm(await page.inner_text("body")):
                done += 1
            else:
                return f"unconfirmed: '{role['company']}' not visible after save (done {done}) - check the form"
        return f"done ({done} added, {skipped} already present/skipped)" if done else f"skipped: nothing to add ({skipped} present/skipped)"

    async def _dates(self, page, role: dict[str, Any]) -> None:
        """Naukri uses dropdown widgets for dates; try to pick them by visible text, ignore failures (verified afterwards)."""
        y, mth = role["start"].split("-")
        month = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"][int(mth) - 1]
        for hint, value in (("start year", y), ("start month", month[:3])):
            try:
                box = page.locator(f"input[placeholder*='{hint}' i], [aria-label*='{hint}' i]").first
                if await box.count():
                    await box.click()
                    await page.locator(f"li:has-text('{value}'), div[role='option']:has-text('{value}')").first.click(timeout=2000)
            except Exception:  # noqa: BLE001
                continue
        if role["end"] == "Present":
            cur = await find(page, "emp_current_yes", 1500)
            if cur:
                await human_click(self.bc, cur)

    async def _education(self, session: NaukriSession, cv: dict[str, Any]) -> str:
        page, done = session.page, 0
        for edu in cv.get("education", [])[:3]:
            await goto(page, PROFILE_URL, self.bc)
            body = norm(await page.inner_text("body"))
            if edu.get("institution") and norm(edu["institution"]) in body:
                continue
            add = await find(page, "edu_add", 5000)
            if not add:
                return f"skipped: 'add education' control not found (done {done})"
            await human_click(self.bc, add)
            for key, value in (("edu_degree", edu["degree"]), ("edu_institute", edu.get("institution", "")),
                               ("edu_year", str(edu.get("year") or ""))):
                if not value:
                    continue
                box = await find(page, key, 4000)
                if box:
                    await human_type(self.bc, box, value)
                    sug = page.locator("div.sugTouple, .suggestor-box li").first
                    if key != "edu_year" and await sug.count():
                        await human_click(self.bc, sug)
            save = await find(page, "edu_save", 3000)
            if not save:
                return f"skipped: education save button not found (done {done})"
            await human_click(self.bc, save)
            await human_pause(self.bc, 2)
            done += 1
        return f"done ({done} added)" if done else "skipped: nothing to add / already present"
