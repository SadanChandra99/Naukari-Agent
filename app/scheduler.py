"""APScheduler wrapper: intervals + jitter + active hours/days + daily run cap + pause/stop."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger

from app.agent import Agent, Kind, RunOutcome
from app.config import ScheduleCfg, Settings
from app.db.repository import Repository

log = logging.getLogger(__name__)


def within_active_window(cfg: ScheduleCfg, now: datetime) -> bool:
    if now.weekday() not in cfg.active_days:
        return False
    if cfg.active_hours is None:
        return True
    start, end = cfg.active_hours
    return start <= now.hour < end if start <= end else (now.hour >= start or now.hour < end)  # wraps midnight


class AgentScheduler:
    KINDS: tuple[str, ...] = ("update", "search", "apply")

    def __init__(self, settings: Settings, agent: Agent, repo: Repository, profiles: list[str]) -> None:
        self.s, self.agent, self.repo = settings, agent, repo
        self.profiles = profiles
        self.tz = ZoneInfo(settings.schedule.timezone)
        self.paused = False
        self._lock = asyncio.Lock()  # one browser job at a time
        self._sched: AsyncIOScheduler | None = None
        self.last_outcome: dict[str, RunOutcome] = {}

    # ---- lifecycle ----------------------------------------------------------- #
    @property
    def running(self) -> bool:
        return self._sched is not None and self._sched.running

    def _interval(self, kind: str) -> int:
        return getattr(self.s.schedule, {"update": "profile_update_interval_minutes",
                                         "search": "job_search_interval_minutes",
                                         "apply": "job_apply_interval_minutes"}[kind])

    def start(self) -> None:
        if self.running:
            return
        sc = self.s.schedule
        self._sched = AsyncIOScheduler(timezone=self.tz)
        now = datetime.now(self.tz)
        slot = 0
        for pname in self.profiles:
            for kind in self.KINDS:
                extra = {}
                if sc.run_on_start:  # stagger first runs; NB next_run_time=None would register the job as paused
                    extra["next_run_time"] = now + timedelta(seconds=30 + 90 * slot)
                slot += 1
                self._sched.add_job(
                    self._tick, IntervalTrigger(minutes=self._interval(kind), jitter=sc.jitter_minutes * 60 or None),
                    args=[kind, pname], id=f"{kind}:{pname}", max_instances=1, coalesce=True,
                    misfire_grace_time=300, **extra)
        self._sched.start()
        log.info("scheduler started", extra={"ctx": {"profiles": self.profiles, "paused": self.paused}})

    def stop(self) -> None:
        if self._sched and self._sched.running:
            self._sched.shutdown(wait=False)
        self._sched = None
        log.info("scheduler stopped")

    def pause(self) -> None:
        self.paused = True

    def resume(self) -> None:
        self.paused = False

    def set_profiles(self, profiles: list[str]) -> None:
        """Switch which profile(s) run; reschedules if currently running."""
        was_running = self.running
        self.stop()
        self.profiles = profiles
        if was_running:
            self.start()

    # ---- execution ------------------------------------------------------------ #
    def _gate(self, profile: str) -> str:
        """Why a scheduled tick must NOT run ('' = go)."""
        if self.paused:
            return "paused"
        if not within_active_window(self.s.schedule, datetime.now(self.tz)):
            return "outside active hours/days"
        if self.repo.runs_today(profile) >= self.s.schedule.max_runs_per_day:
            return f"daily run cap {self.s.schedule.max_runs_per_day} reached"
        if self.agent.breaker.is_open():
            return f"circuit breaker open ({self.agent.breaker.remaining_hours():.1f}h left)"
        return ""

    async def _tick(self, kind: str, profile: str) -> None:
        if why := self._gate(profile):
            log.info("tick %s/%s skipped: %s", profile, kind, why)
            return
        await self.run_now(kind, profile)  # type: ignore[arg-type]

    async def run_now(self, kind: Kind, profile: str | None = None, ignore_gates: bool = False) -> RunOutcome:
        """Run immediately (API 'trigger now' / --once). Serialised with scheduled runs."""
        profile = profile or self.profiles[0]
        async with self._lock:
            out = await self.agent.run(kind, profile)
        self.last_outcome[f"{profile}:{kind}"] = out
        return out

    def status(self) -> dict:
        jobs = self._sched.get_jobs() if self._sched else []
        return {
            "running": self.running, "paused": self.paused, "profiles": self.profiles,
            "breaker_open": self.agent.breaker.is_open(), "breaker_hours_left": round(self.agent.breaker.remaining_hours(), 2),
            "next_runs": {j.id: j.next_run_time.isoformat() if j.next_run_time else None for j in jobs},
            "last_outcomes": {k: {"ok": v.ok, "detail": v.detail} for k, v in self.last_outcome.items()},
        }
