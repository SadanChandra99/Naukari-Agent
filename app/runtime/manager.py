"""Parallel run manager: starts / stops runs for several profiles at once.

* every run is its own asyncio task with its own ContextVars (profile), so runs cannot see each other;
* the scheduler's per-profile lock stops the same profile running twice; its semaphore caps concurrent browsers;
* every run is live: there is no dry-run mode;
* one run failing, being blocked or hitting a CAPTCHA never touches the others.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.agent import Kind
from app.config import Settings, load_settings
from app.db.repository import Repository
from app.errors import ConfigError
from app.runtime.events import CURRENT_PLATFORM, CURRENT_PROFILE, EventBus
from app.scheduler import AgentScheduler

log = logging.getLogger("app.runtime")
ACTIVE = ("queued", "running", "needs_human")
AUTO_MIN_MINUTES, AUTO_MAX_MINUTES = 5, 24 * 60  # >= 5 min keeps us from hammering Naukri


class RunRejected(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Run:
    id: str
    profile: str
    kind: str
    status: str = "queued"  # queued | running | needs_human | done | failed | stopped
    detail: str = ""
    task: asyncio.Task | None = field(default=None, repr=False)

    @property
    def platform(self) -> str:
        return platform_of(self.kind)

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "profile": self.profile, "kind": self.kind, "platform": self.platform,
                "status": self.status, "detail": self.detail}


def platform_of(kind: str) -> str:
    return "linkedin" if kind == "linkedin" else "naukri"


def expand(kind: str, li_enabled: bool) -> list[str]:
    """'both' = a Naukri search&apply run AND a LinkedIn run, started side by side (LinkedIn only when the user switched it on)."""
    if kind == "both":
        return ["cycle", *(["linkedin"] if li_enabled else [])]
    return [kind]


class RunManager:
    def __init__(self, settings: Settings, scheduler: AgentScheduler, repo: Repository, bus: EventBus) -> None:
        self.s, self.scheduler, self.repo, self.bus = settings, scheduler, repo, bus
        self.runs: dict[str, Run] = {}
        self.auto: dict[str, Any] | None = None  # repeat-schedule state (None = off)
        self._auto_task: asyncio.Task | None = None
        bus.hooks.append(self._on_event)

    def _on_event(self, ev: dict[str, Any]) -> None:
        plat = (ev.get("data") or {}).get("platform") or None
        if ev["type"] == "challenge":
            self.note_challenge(ev["profile"], platform=plat)
        elif ev["type"] == "challenge_solved":
            self.note_challenge(ev["profile"], solved=True, platform=plat)

    # ---- settings -------------------------------------------------------------- #
    def refresh_settings(self) -> None:
        """Re-read config + profile folders so UI edits apply to the next run without a restart (in place: Agent and
        Scheduler hold this same Settings object)."""
        fresh = load_settings(self.s.config_path or None)
        for name in type(fresh).model_fields:
            if name in ("config_path",):
                continue
            setattr(self.s, name, getattr(fresh, name))

    # ---- queries ----------------------------------------------------------------- #
    def active_runs(self, profile: str, platform: str | None = None) -> list[Run]:
        return [r for r in self.runs.values() if r.profile == profile and r.status in ACTIVE and (platform is None or r.platform == platform)]

    def active_for(self, profile: str, platform: str | None = None) -> Run | None:
        return next(iter(self.active_runs(profile, platform)), None)

    def status_of(self, profile: str, platform: str | None = None) -> str:
        """Status of one site (naukri | linkedin), or of the user overall when platform is None (any active run wins)."""
        r = self.active_for(profile, platform)
        if r:
            return r.status
        p = next((p for p in self.s.profiles if p.name == profile), None)
        if p is not None and not p.enabled:
            return "disabled"
        scopes = [profile + (":linkedin" if platform == "linkedin" else "")] if platform else [profile, profile + ":linkedin"]
        if any(self.scheduler.agent.breaker_for(sc).is_open() for sc in scopes):
            return "blocked"
        last = next((r for r in sorted(self.runs.values(), key=lambda r: r.id, reverse=True)
                     if r.profile == profile and (platform is None or r.platform == platform)), None)
        return "error" if last and last.status == "failed" else "idle"

    def list(self, profile: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        mem = {r.id: r.public() for r in self.runs.values() if not profile or r.profile == profile}
        for row in self.repo.list_run_rows(profile, limit):
            mem.setdefault(row["id"], {"id": row["id"], "profile": row["profile"], "kind": row["kind"], "platform": platform_of(row["kind"]),
                                       "status": row["status"], "detail": row["detail"] or ""})
        return list(mem.values())[:limit]

    def _validate(self, n: str, kind: str = "all") -> None:
        try:
            prof = self.s.get_profile(n)
        except ConfigError as e:
            raise RunRejected(str(e), 404) from e
        if not prof.enabled:
            raise RunRejected(f"profile '{n}' is disabled", 409)
        try:
            if kind != "linkedin":
                self.s.credentials(prof)  # the Naukri login (not needed for a LinkedIn-only run)
            if kind in ("linkedin", "both") and self.s.effective_search(prof).li_enabled:
                self.s.linkedin_credentials(prof)
            elif kind == "linkedin":
                raise ConfigError("LinkedIn is switched off for this user (Edit user, LinkedIn)")
            self.s.load_profile_data(prof)
        except ConfigError as e:
            raise RunRejected(f"'{n}': {e}", 422) from e

    # ---- start / stop -------------------------------------------------------------- #
    def start(self, profiles: list[str] | str, kind: Kind = "all") -> list[Run]:
        self.refresh_settings()
        if profiles == "all":
            names = [p.name for p in self.s.profiles if p.enabled]
        else:
            names = list(dict.fromkeys(profiles))
        if not names:
            raise RunRejected("no profiles selected")
        plan: list[tuple[str, str]] = []
        for n in names:  # validate EVERYTHING first so a bad entry doesn't leave half the batch started
            self._validate(n, kind)
            for k in expand(kind, self.s.effective_search(self.s.get_profile(n)).li_enabled):
                if self.active_for(n, platform_of(k)):
                    raise RunRejected(f"profile '{n}' already has a {platform_of(k).title()} run in progress", 409)
                plan.append((n, k))
        out = []
        for n, k in plan:  # every (user, site) is its own task: they all run side by side
            run = Run(uuid.uuid4().hex[:12], n, k)
            self.runs[run.id] = run
            self.repo.insert_run(run.id, n, k, "queued")
            run.task = asyncio.create_task(self._execute(run), name=f"run-{n}-{run.platform}-{run.id}")
            out.append(run)
        return out

    async def _execute(self, run: Run) -> None:
        CURRENT_PROFILE.set(run.profile)
        CURRENT_PLATFORM.set(run.platform)
        try:
            self.bus.publish(run.profile, "run", f"Run started ({run.kind})", {"run_id": run.id, "status": "queued", "platform": run.platform})
            self._set(run, "running")
            out = await self.scheduler.run_now(run.kind, run.profile)  # waits for the browser semaphore
            self._set(run, "done" if out.ok else "failed", out.detail, finished=True)
        except asyncio.CancelledError:
            self._set(run, "stopped", "stopped by user", finished=True)
            raise
        except Exception as e:  # noqa: BLE001 - isolation: never propagate into other runs
            log.exception("run crashed")
            self._set(run, "failed", f"{type(e).__name__}: {e}", finished=True)

    def _set(self, run: Run, status: str, detail: str = "", finished: bool = False) -> None:
        run.status, run.detail = status, detail or run.detail
        self.repo.update_run(run.id, status, run.detail, finished)
        self.bus.publish(run.profile, "run", f"Run {status}" + (f": {run.detail[:200]}" if detail else ""),
                         {"run_id": run.id, "status": status, "platform": run.platform}, "ERROR" if status == "failed" else "INFO")

    def note_challenge(self, profile: str, solved: bool = False, platform: str | None = None) -> None:
        r = self.active_for(profile, platform)  # a LinkedIn security check never flags the user's Naukri run
        if r:
            self._set(r, "running" if solved else "needs_human", "CAPTCHA/OTP: solve it in the browser window" if not solved else "")

    async def stop(self, run_id: str) -> Run:
        run = self.runs.get(run_id)
        if not run:
            raise RunRejected("unknown run", 404)
        if run.task and not run.task.done():
            run.task.cancel()
            await asyncio.gather(run.task, return_exceptions=True)  # waits for the browser to close
        return run

    async def stop_profile(self, profile: str, platform: str | None = None) -> bool:
        """Stop the user's active run(s): one site, or every site when platform is None."""
        runs = self.active_runs(profile, platform)
        if not runs:
            return False
        await asyncio.gather(*(self.stop(r.id) for r in runs))
        return True

    async def shutdown(self) -> None:
        if self._auto_task and not self._auto_task.done():  # keep the saved schedule so a restart resumes it
            self._auto_task.cancel()
            await asyncio.gather(self._auto_task, return_exceptions=True)
        tasks = [r.task for r in self.runs.values() if r.task and not r.task.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    # ---- repeat schedule: "search + apply every N minutes" ---------------------------------------- #
    @property
    def _auto_file(self):  # noqa: ANN202
        from pathlib import Path
        return Path(self.s.storage.data_dir) / "auto_repeat.json"

    def auto_status(self) -> dict[str, Any]:
        a = self.auto
        if not a:
            return {"active": False, "min_interval_minutes": AUTO_MIN_MINUTES, "max_interval_minutes": AUTO_MAX_MINUTES}
        return {"active": True, "profiles": a["profiles"], "interval_minutes": a["interval_minutes"], "kind": a["kind"],
                "rounds": a["rounds"], "started_at": a["started_at"], "next_run_at": a["next_at"],
                "min_interval_minutes": AUTO_MIN_MINUTES, "max_interval_minutes": AUTO_MAX_MINUTES}

    def start_auto(self, profiles: list[str] | str, interval_minutes: int, kind: Kind = "cycle", persist: bool = True) -> dict[str, Any]:
        """Every `interval_minutes`, start a run for each selected profile that is idle (a profile still busy is skipped that round;
        a profile that is paused or has an open circuit breaker is skipped too). The first round starts immediately."""
        self.refresh_settings()
        if not AUTO_MIN_MINUTES <= interval_minutes <= AUTO_MAX_MINUTES:
            raise RunRejected(f"interval must be between {AUTO_MIN_MINUTES} minutes and {AUTO_MAX_MINUTES // 60} hours")
        if kind not in ("cycle", "all", "linkedin", "both"):
            raise RunRejected("repeat schedule supports 'cycle' (Naukri search & apply), 'all' (also update the Naukri profile), "
                              "'linkedin' or 'both' (Naukri + LinkedIn)")
        names = [p.name for p in self.s.profiles if p.enabled] if profiles == "all" else list(dict.fromkeys(profiles))
        if not names:
            raise RunRejected("no profiles selected")
        for n in names:
            self._validate(n, kind)
        self.stop_auto(clear=False)
        self.auto = {"profiles": names, "interval_minutes": interval_minutes, "kind": kind, "rounds": 0,
                     "started_at": time.time(), "next_at": time.time()}
        if persist:
            self._auto_file.parent.mkdir(parents=True, exist_ok=True)
            self._auto_file.write_text(json.dumps({"profiles": names, "interval_minutes": interval_minutes, "kind": kind}))
        self._auto_task = asyncio.create_task(self._auto_loop(), name="auto-repeat")
        self.bus.publish("system", "auto", f"Repeat schedule ON: {', '.join(names)} every {interval_minutes} min ({kind}, LIVE)")
        return self.auto_status()

    def stop_auto(self, clear: bool = True) -> None:
        """Stops repeating. Runs already in progress finish normally (use Stop on the user to cancel those)."""
        if self._auto_task and not self._auto_task.done():
            self._auto_task.cancel()
        self._auto_task, was = None, self.auto
        self.auto = None
        if clear:
            self._auto_file.unlink(missing_ok=True)
            if was:
                self.bus.publish("system", "auto", "Repeat schedule OFF")

    def restore_auto(self) -> None:
        """Resume a repeat schedule saved before a restart (it was confirmed when it was created)."""
        try:
            d = json.loads(self._auto_file.read_text())
        except (OSError, ValueError):
            return
        try:
            self.start_auto(d["profiles"], int(d["interval_minutes"]), d.get("kind", "cycle"), persist=False)
        except (RunRejected, KeyError, TypeError, ValueError) as e:
            log.warning("saved repeat schedule not restored: %s", e)

    async def _auto_loop(self) -> None:
        while self.auto:
            a = self.auto
            a["rounds"] += 1
            self._auto_round(a)
            a["next_at"] = time.time() + a["interval_minutes"] * 60
            await asyncio.sleep(a["interval_minutes"] * 60)

    def _with_refresh(self, name: str, kind: str) -> str:
        """Naukri rounds: when the profile hasn't been refreshed for `refresh_every_minutes`, run 'all' (update the profile FIRST, then search and
        apply) instead of 'cycle', so recruiters see a freshly updated profile at the time we apply."""
        if kind != "cycle":
            return kind
        every = self.s.effective_update(self.s.get_profile(name)).refresh_every_minutes
        key = f"profile_refreshed_at:{name}"
        last = float(self.repo.kv_get(key, "0") or 0)
        if every == 0 or time.time() - last >= every * 60 - 30:  # 30 s of slack so a 30-min schedule refreshes every round
            self.repo.kv_set(key, str(time.time()))
            return "all"
        return kind

    def _auto_round(self, a: dict[str, Any]) -> None:
        """One round: for every selected user, start whatever is idle. Naukri and LinkedIn are judged separately, so a LinkedIn run that is
        still going (or a LinkedIn block) never holds back the user's Naukri run, and vice versa."""
        started = 0
        for n in a["profiles"]:
            skipped: list[str] = []
            try:
                li_on = self.s.effective_search(self.s.get_profile(n)).li_enabled
                todo: list[str] = []
                for k in expand(a["kind"], li_on):
                    plat = platform_of(k)
                    scope = n + (":linkedin" if plat == "linkedin" else "")
                    if n in self.scheduler.paused_profiles:
                        skipped.append(f"{plat}: paused")
                    elif self.scheduler.agent.breaker_for(scope).is_open():
                        skipped.append(f"{plat}: blocked (circuit breaker open)")
                    elif self.active_for(n, plat):
                        skipped.append(f"{plat}: previous run still in progress")
                    else:
                        todo.append(k)
                for k in todo:
                    k = self._with_refresh(n, k)
                    self.start([n], k)
                    started += 1
            except RunRejected as e:
                skipped.append(str(e))
            except Exception as e:  # noqa: BLE001 - one bad profile must not kill the schedule
                log.exception("repeat round failed for %s", n)
                skipped.append(f"{type(e).__name__}: {e}")
            if skipped:
                self.bus.publish(n, "auto", f"Repeat round {a['rounds']}: skipped ({'; '.join(skipped)})", level="WARNING")
        self.bus.publish("system", "auto", f"Repeat round {a['rounds']}: started {started} run(s) for {len(a['profiles'])} user(s); next in {a['interval_minutes']} min")
