"""Profile refresh: each action is independently switchable and never invents information.

Naukri's "last updated" timestamp changes whenever the profile is saved, so rotating a harmless variation of
the headline/summary (variants YOU supply, all true) is enough to register as a fresh update.
"""
from __future__ import annotations

import logging
from pathlib import Path

from app.config import ProfileCfg, ProfileData, ProfileUpdateCfg, Settings
from app.db.repository import Repository
from app.errors import BlockedError
from app.naukri.browser import NaukriSession, exists, find, find_all, goto, human_click, human_pause, human_type
from app.util import norm, resume_payload, rotate_text

log = logging.getLogger(__name__)
PROFILE_URL = "https://www.naukri.com/mnjuser/profile"


class ProfileUpdater:
    def __init__(self, settings: Settings, repo: Repository) -> None:
        self.settings, self.repo, self.bc = settings, repo, settings.browser

    def _next_text(self, profile: str, key: str, variants: list[str], current: str) -> str | None:
        idx = self.repo.kv_incr(f"rot:{profile}:{key}")
        return rotate_text(variants, idx, base=current)

    async def run(self, session: NaukriSession, profile: ProfileCfg, data: ProfileData,
                  cfg: ProfileUpdateCfg) -> dict[str, str]:
        page, a = session.page, cfg.actions
        await goto(page, PROFILE_URL, self.bc)
        results: dict[str, str] = {}

        plan = [
            ("edit_headline", a.edit_headline, lambda: self._headline(session, profile, cfg)),
            ("update_summary", a.update_summary, lambda: self._summary(session, profile, cfg)),
            ("skills", a.add_skills or a.remove_skills, lambda: self._skills(session, data, cfg, a.add_skills, a.remove_skills)),
            ("reupload_resume", a.reupload_resume, lambda: self._resume(session, profile, data)),
            ("complete_profile", a.complete_profile, lambda: self._complete_profile(session, data)),
        ]
        for name, enabled, fn in plan:
            if not enabled:
                continue
            try:
                results[name] = await fn()
            except BlockedError:
                raise
            except Exception as e:  # noqa: BLE001 - one broken action must not stop the others
                results[name] = f"failed: {type(e).__name__}: {e}"
                log.warning("profile action %s failed: %s", name, e)
            await human_pause(self.bc, 1.5)

        if a.touch_timestamp and not any(v == "done" for v in results.values()):
            try:
                results["touch_timestamp"] = await self._headline(session, profile, cfg, touch_only=True)
            except Exception as e:  # noqa: BLE001
                results["touch_timestamp"] = f"failed: {type(e).__name__}: {e}"
        log.info("profile update finished", extra={"ctx": {"profile": profile.name, **results}})
        return results

    # ---- individual actions ------------------------------------------------ #
    async def _edit_text(self, session: NaukriSession, edit_key: str, area_key: str, save_key: str,
                         pname: str, rot_key: str, variants: list[str], touch_only: bool = False) -> str:
        page = session.page
        icon = await find(page, edit_key, 6000)
        if not icon:
            return "skipped: edit control not found"
        await human_click(self.bc, icon)
        area = await find(page, area_key, 5000)
        if not area:
            return "skipped: text area not found"
        current = (await area.input_value()).strip()
        new = current if touch_only else self._next_text(pname, rot_key, variants, current)
        if not new:
            return "skipped: nothing to write (no variants and field empty)"
        await human_type(self.bc, area, new)
        save = await find(page, save_key, 3000)
        if not save:
            return "skipped: save button not found"
        await human_click(self.bc, save)
        await exists(page, "save_success", 4000)
        return "done"

    async def _headline(self, session: NaukriSession, profile: ProfileCfg, cfg: ProfileUpdateCfg,
                        touch_only: bool = False) -> str:
        return await self._edit_text(session, "headline_edit_icon", "headline_textarea", "headline_save",
                                     profile.name, "headline", cfg.headline_variants, touch_only)

    async def _summary(self, session: NaukriSession, profile: ProfileCfg, cfg: ProfileUpdateCfg) -> str:
        if not cfg.summary_variants:
            return "skipped: no summary_variants configured"
        return await self._edit_text(session, "summary_edit_icon", "summary_textarea", "summary_save",
                                     profile.name, "summary", cfg.summary_variants)

    async def _skills(self, session: NaukriSession, data: ProfileData, cfg: ProfileUpdateCfg,
                      add: bool, remove: bool) -> str:
        page = session.page
        icon = await find(page, "skills_edit_icon", 6000)
        if not icon:
            return "skipped: key-skills editor not found"
        await human_click(self.bc, icon)
        changed = []

        if add:
            truthful = {norm(s.name) for s in data.skills}
            for skill in cfg.skills_to_add:
                if norm(skill) not in truthful:  # never add a skill that isn't in profile_data.yaml
                    log.warning("refusing to add skill '%s': not in profile_data.yaml", skill)
                    continue
                chips = [norm(await c.inner_text()) for c in await find_all(page, "skill_chip")]
                if norm(skill) in chips:
                    continue
                box = await find(page, "skills_input", 3000)
                if not box:
                    break
                await human_type(self.bc, box, skill)
                for sug in await find_all(page, "skill_suggestion"):
                    if norm(await sug.inner_text()) == norm(skill):
                        await human_click(self.bc, sug)
                        changed.append(f"+{skill}")
                        break

        if remove:
            for skill in cfg.skills_to_remove:
                for chip in await find_all(page, "skill_chip"):
                    if norm(await chip.inner_text()) == norm(skill):
                        x = chip.locator(".icon-close, i.close, .remove, .cross").first
                        if await x.count():
                            await human_click(self.bc, x)
                            changed.append(f"-{skill}")
                        break

        save = await find(page, "skills_save", 3000)
        if save and changed:
            await human_click(self.bc, save)
            await exists(page, "save_success", 4000)
            return "done"
        return "skipped: no skill changes needed" if not changed else "skipped: save button not found"

    async def _complete_profile(self, session: NaukriSession, data: ProfileData) -> str:
        """Clear Naukri's 'pending action' for the current-job description (worth +8% completeness).
        Only fills a description that is empty or a stub (<40 chars) and only from profile data; never overwrites real text."""
        page = session.page
        await goto(page, PROFILE_URL, self.bc)
        pend = page.locator(".pend-act-txt:has-text('job summary')").first
        if not await pend.count():
            return "skipped: no pending job-summary action (profile already complete)"
        if not data.current_job_description:
            return "skipped: set current_job_description in profile data (or current_job_description.txt)"
        await human_click(self.bc, pend)
        await human_pause(self.bc, 1.5)
        add = page.locator("text=/Add job profile/i").first
        if await add.count():
            await human_click(self.bc, add)
        ta = await find(page, "job_desc_textarea", 8000)
        if not ta:
            return "skipped: job description editor not found"
        if len((await ta.input_value()).strip()) >= 40:
            return "skipped: description already present"
        await ta.fill(data.current_job_description[:4000])
        save = await find(page, "headline_save", 3000)
        if not save:
            return "skipped: save button not found"
        await human_click(self.bc, save)
        await human_pause(self.bc, 2)
        return "done"

    async def _resume(self, session: NaukriSession, profile: ProfileCfg, data: ProfileData) -> str:
        path = Path(profile.resume_path)
        if not profile.resume_path or not path.exists():
            return f"skipped: resume not found at '{profile.resume_path}'"
        inp = await find(session.page, "resume_file_input", 5000, visible=False)
        if not inp:
            return "skipped: resume file input not found"
        await inp.set_input_files(resume_payload(str(path), data.name))
        # Naukri shows "Resume has been successfully uploaded." - only claim success when we see it.
        if await exists(session.page, "save_success", 10000):
            return "done"
        return "unconfirmed: no success message seen (check the profile)"
