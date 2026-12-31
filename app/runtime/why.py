"""Plain-language answer to "why is the agent not applying for this user on this site right now?" (shown on every dashboard card).

The reasons are checked from the most to the least specific, and the first one that applies wins:
running now -> needs you -> switched off -> paused -> blocked for safety -> last run failed -> daily limit reached ->
jobs waiting for your answer -> nothing new found -> waiting for the next scheduled round -> no schedule.
"""
from __future__ import annotations

from typing import Any

from app.config import Settings


def _auto_covers(kind: str, platform: str, li_on: bool) -> bool:
    """Does the repeat schedule of this kind ever start a run on `platform`?"""
    if platform == "linkedin":
        return kind == "linkedin" or (kind == "both" and li_on)
    return kind in ("cycle", "all", "both")


def explain(settings: Settings, manager: Any, profile: str, platform: str, stats: dict[str, Any]) -> dict[str, Any]:
    """`stats` = repo.platform_stats(profile, platform) (already computed for the card). Returns
    {"level": "ok"|"info"|"warn"|"error", "text": str, "next_run_at": epoch seconds | None}."""
    label = "LinkedIn" if platform == "linkedin" else "Naukri"
    auto = manager.auto
    nxt = auto["next_at"] if auto and profile in auto["profiles"] else None

    def out(level: str, text: str, with_next: bool = False) -> dict[str, Any]:
        return {"level": level, "text": text, "next_run_at": nxt if with_next else None}

    prof = next((p for p in settings.profiles if p.name == profile), None)
    if prof is None:
        return out("error", "This user no longer exists.")
    if manager.recovering:
        return out("warn", "The browser had a problem: the agent stopped everything, is cleaning the browser and will start your runs again by itself.")
    run = manager.active_for(profile, platform)
    if run is not None:
        if run.status == "needs_human":
            return out("warn", f"{label} is waiting for you: solve the CAPTCHA or security check in the browser window, then it carries on.")
        if run.status == "queued":
            return out("info", f"{label} is queued: it starts as soon as a browser slot is free.")
        return out("ok", f"{label} is running now.")
    if not prof.enabled:
        return out("warn", "This user is switched off, so nothing runs for them.")
    cfg = settings.effective_search(prof)
    if platform == "linkedin" and not cfg.li_enabled:
        return out("info", "LinkedIn is switched off for this user (Edit user, LinkedIn).")
    if profile in manager.scheduler.paused_profiles:
        return out("warn", "Paused: this user's schedule is paused. Click Resume schedule to continue.")
    scope = profile + (":linkedin" if platform == "linkedin" else "")
    breaker = manager.scheduler.agent.breaker_for(scope)
    if breaker.is_open():
        hours = breaker.remaining_hours()
        left = f"{round(hours * 60)} min" if hours < 1 else f"{hours:.1f} h"
        return out("error", f"Paused for safety for another {left}: {label} failed or looked blocked several times in a row. "
                            "Click Reset block timer to try again now.")
    if auto and profile in auto["profiles"] and not _auto_covers(auto["kind"], platform, cfg.li_enabled):
        return out("warn", f"The repeat schedule runs only {'Naukri' if platform == 'linkedin' else 'LinkedIn'}, so {label} never starts by itself. "
                           f"Restart the schedule with 'Naukri + LinkedIn', or click Start {label}.")
    last = stats.get("last_run") or None
    detail = (last or {}).get("detail") or ""
    if last and last.get("status") == "failed":
        if detail.startswith("browser:"):
            return out("error", "Can't reach your browser. Start Chromium (start-chromium.command / .bat, remote-debugging port 9222) and keep it open. "
                                "The agent already tried to clean and restart it by itself; it retries on the next round.", True)
        return out("error", f"The last run failed: {detail[:200] or 'unknown error'}. It retries on the next round.", True)
    cap = cfg.li_max_applications_per_day if platform == "linkedin" else cfg.max_applications_per_day
    if cap and stats.get("applied_today", 0) >= cap:
        return out("info", f"Done for today: reached the daily limit of {cap} applications on {label}. It continues tomorrow, "
                           "or raise 'applications per day' in Edit (applies at once).")
    if stats.get("needs_input", 0):
        n = stats["needs_input"]
        return out("warn", f"{n} job{'s are' if n != 1 else ' is'} waiting for your answer, so the agent skipped {'them' if n != 1 else 'it'} for now. "
                           "Answer them under Questions.", True)
    if not last:
        return out("info", f"{label} has not run yet for this user. Click Start {label}, or turn on the repeat schedule.")
    if stats.get("queued", 0) == 0:
        return out("info", f"Nothing new to apply to on {label} right now: the last search found no new matching jobs "
                           "(everything else is already applied, skipped or filtered by your preferences).", True)
    if auto and profile in auto["profiles"]:
        return out("info", f"Waiting for the next scheduled round ({auto['interval_minutes']} min repeat).", True)
    return out("info", f"No repeat schedule is on, so {label} only runs when you click Start {label}.")

