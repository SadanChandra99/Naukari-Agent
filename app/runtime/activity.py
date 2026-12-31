"""What the agent is doing RIGHT NOW, per (user, site): one small object the dashboard shows as the "Right now" line.

Stages call `TRACKER.set(...)` where they begin (the existing `set_stage` already does, for every search / apply step); the tracker keeps the
latest per (profile, platform), publishes a typed `activity` event on the bus when it changes, and `now()` turns it into the card's answer
(also covering the states in which nothing runs: waiting for the next round, paused, blocked, outside active hours, needs you).

Observability only: nothing here changes what the agent does.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from app.runtime.events import CURRENT_PLATFORM, CURRENT_PROFILE, EventBus
from app.runtime.reasons import PHASES

PHASES.setdefault("starting", "Starting")

# set_stage() names -> phase. First matching prefix wins.
_STAGES: list[tuple[str, str]] = [
    ("visibility", "profile_refresh"), ("update", "profile_refresh"), ("profile", "profile_refresh"),
    ("search:detail", "evaluating"), ("linkedin:search", "searching"), ("search", "searching"),
    ("apply:early-access", "early_access_interest"), ("apply:chatbot", "answering_questions"),
    ("linkedin:apply", "applying"), ("apply", "applying"), ("nvite", "nvites"), ("verify", "verifying_applied"),
]
# log lines (bus events) that tell more precisely what a company-site / mailbox step is
_STEP_PHASE = {"agent": "company_site_apply"}
_MAIL_HINTS = ("verification code", "verification email", "email verified", "mailbox")


def _job_ref(job: Any) -> dict[str, Any] | None:
    if not job:
        return None
    g = (lambda k: job.get(k)) if isinstance(job, dict) else (lambda k: getattr(job, k, None))
    return {"id": g("job_id"), "title": g("title"), "company": g("company"), "url": g("url")}


class ActivityTracker:
    def __init__(self) -> None:
        self.bus: EventBus | None = None
        self._now: dict[tuple[str, str], dict[str, Any]] = {}

    def attach(self, bus: EventBus) -> None:
        self.bus = bus
        bus.hooks.append(self._on_event)

    # ---- writing ------------------------------------------------------------------------------ #
    def set(self, phase: str, detail: str = "", job: Any = None, step: str = "", profile: str = "", platform: str = "") -> None:
        profile = profile or CURRENT_PROFILE.get()
        platform = platform or CURRENT_PLATFORM.get() or "naukri"
        if not profile:
            return
        key = (profile, platform)
        ref = _job_ref(job)
        prev = self._now.get(key)
        if ref is None and prev and phase in ("applying", "answering_questions", "company_site_apply") and prev.get("job"):
            ref = prev["job"]  # sub-steps of the same job keep showing the job and its position in the queue
            step = step or prev.get("step", "")
        cur = {"phase": phase, "detail": detail[:200], "job": ref, "step": step, "since": prev["since"] if prev and prev["phase"] == phase and
               (prev.get("job") or {}).get("id") == (ref or {}).get("id") else time.time()}
        self._now[key] = cur
        if prev and (prev["phase"], prev["detail"], prev.get("step")) == (cur["phase"], cur["detail"], cur["step"]):
            return
        if self.bus:
            label = PHASES.get(phase, phase)
            msg = f"{label}: {detail}" if detail else label
            self.bus.publish(profile, "activity", msg, {"platform": platform, "phase": phase, "detail": cur["detail"], "job": ref, "step": step})

    def clear(self, profile: str, platform: str = "") -> None:
        for key in [k for k in self._now if k[0] == profile and (not platform or k[1] == platform)]:
            self._now.pop(key, None)

    def from_stage(self, name: str) -> None:
        low = name.lower()
        for prefix, phase in _STAGES:
            if low.startswith(prefix):
                tail = name.split(":", 1)[1].strip() if ":" in name else ""
                self.set(phase, tail if phase in ("searching", "evaluating") else self._job_detail(phase, tail))
                return

    def _job_detail(self, phase: str, tail: str) -> str:
        cur = self._now.get((CURRENT_PROFILE.get(), CURRENT_PLATFORM.get() or "naukri"))
        if phase in ("applying", "answering_questions") and cur and cur.get("job"):
            j = cur["job"]
            return f"{j.get('title') or ''} at {j.get('company') or ''}".strip()
        return tail

    def _on_event(self, ev: dict[str, Any]) -> None:
        typ, msg = ev["type"], ev.get("message", "")
        data = ev.get("data") or {}
        plat = data.get("platform") or ""
        if typ in _STEP_PHASE:
            self.set(_STEP_PHASE[typ], msg.removeprefix("agent step: ")[:160], profile=ev["profile"], platform=plat)
        elif typ == "log" and any(h in msg.lower() for h in _MAIL_HINTS):
            self.set("company_site_apply", msg[:160], profile=ev["profile"], platform=plat)
        elif typ == "qa":
            self.set("answering_questions", msg[:160], profile=ev["profile"], platform=plat)

    # ---- reading ------------------------------------------------------------------------------- #
    def current(self, profile: str, platform: str) -> dict[str, Any] | None:
        return self._now.get((profile, platform))

    def now(self, settings: Any, manager: Any, profile: str, platform: str, why: dict[str, Any], tz: Any = None) -> dict[str, Any]:
        """The card's "Right now" object: {phase, label, detail, job, step, since, elapsed_s, level, next_run_at}.

        While a run is active it is the latest tracked stage; otherwise it is derived from the same checks `why.explain` uses
        (paused / blocked / waiting for the next round / outside active hours / needs you)."""
        run = manager.active_for(profile, platform)
        t = time.time()
        if run is not None:
            if run.status == "needs_human":
                return self._out("needs_you", "Solve the CAPTCHA or security check in the browser window", None, "", t, "warn")
            if run.status == "queued":
                return self._out("starting", "Waiting for a free browser slot", None, "", t, "info")
            cur = self._now.get((profile, platform))
            if cur:
                return self._out(cur["phase"], cur["detail"], cur["job"], cur["step"], cur["since"], "ok")
            return self._out("starting", "", None, "", t, "ok")
        text = why.get("text", "")
        nxt = why.get("next_run_at")
        if profile in manager.scheduler.paused_profiles:
            return self._out("paused", "Paused by you", None, "", t, "warn")
        scope = profile + (":linkedin" if platform == "linkedin" else "")
        if manager.scheduler.agent.breaker_for(scope).is_open():
            return self._out("blocked", text, None, "", t, "error")
        if getattr(manager, "recovering", False):
            return self._out("blocked", "Cleaning the browser, then it starts again by itself", None, "", t, "warn")
        auto = manager.auto
        if auto and profile in auto["profiles"]:
            from app.scheduler import within_active_window
            sched = settings.schedule
            zone = tz or manager.scheduler.tz
            if not within_active_window(sched, datetime.now(zone)):
                start, end = (sched.active_hours or [0, 24])
                return self._out("outside_active_hours", f"Active hours are {start:02d}:00 to {end:02d}:00", None, "", t, "info", nxt)
            return self._out("waiting_next_round", text if why.get("level") in ("warn", "error") else "", None, "", t, why.get("level", "info"), nxt)
        if why.get("level") in ("warn", "error"):
            return self._out("needs_you", text, None, "", t, why["level"], nxt)
        return self._out("idle", text, None, "", t, "info", nxt)

    @staticmethod
    def _out(phase: str, detail: str, job: Any, step: str, since: float, level: str, next_run_at: float | None = None) -> dict[str, Any]:
        return {"phase": phase, "label": PHASES.get(phase, phase), "detail": detail, "job": job, "step": step, "since": since,
                "elapsed_s": max(0, int(time.time() - since)), "level": level, "next_run_at": next_run_at}


TRACKER = ActivityTracker()
