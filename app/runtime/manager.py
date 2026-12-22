"""Parallel run manager: starts / stops runs for several profiles at once.

* every run is its own asyncio task with its own ContextVars (profile, dry-run flag), so runs cannot see each other;
* the scheduler's per-profile lock stops the same profile running twice; its semaphore caps concurrent browsers;
* going live needs the profile to be approved AND an explicit `confirm_live` from the caller;
* one run failing, being blocked or hitting a CAPTCHA never touches the others.
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from app.agent import Kind
from app.config import RUN_DRY_RUN, Settings, load_settings
from app.db.repository import Repository
from app.errors import ConfigError
from app.runtime.events import CURRENT_PROFILE, EventBus
from app.scheduler import AgentScheduler

log = logging.getLogger("app.runtime")
ACTIVE = ("queued", "running", "needs_human")


class RunRejected(Exception):
    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Run:
    id: str
    profile: str
    kind: str
    dry_run: bool
    status: str = "queued"  # queued | running | needs_human | done | failed | stopped
    detail: str = ""
    task: asyncio.Task | None = field(default=None, repr=False)

    def public(self) -> dict[str, Any]:
        return {"id": self.id, "profile": self.profile, "kind": self.kind, "dry_run": self.dry_run,
                "status": self.status, "detail": self.detail}


class RunManager:
    def __init__(self, settings: Settings, scheduler: AgentScheduler, repo: Repository, bus: EventBus) -> None:
        self.s, self.scheduler, self.repo, self.bus = settings, scheduler, repo, bus
        self.runs: dict[str, Run] = {}
        bus.hooks.append(self._on_event)

    def _on_event(self, ev: dict[str, Any]) -> None:
        if ev["type"] == "challenge":
            self.note_challenge(ev["profile"])
        elif ev["type"] == "challenge_solved":
            self.note_challenge(ev["profile"], solved=True)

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
    def active_for(self, profile: str) -> Run | None:
        return next((r for r in self.runs.values() if r.profile == profile and r.status in ACTIVE), None)

    def status_of(self, profile: str) -> str:
        r = self.active_for(profile)
        if r:
            return r.status
        p = next((p for p in self.s.profiles if p.name == profile), None)
        if p is not None and not p.enabled:
            return "disabled"
        if self.scheduler.agent.breaker_for(profile).is_open():
            return "blocked"
        last = next((r for r in sorted(self.runs.values(), key=lambda r: r.id, reverse=True) if r.profile == profile), None)
        return "error" if last and last.status == "failed" else "idle"

    def list(self, profile: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        mem = {r.id: r.public() for r in self.runs.values() if not profile or r.profile == profile}
        for row in self.repo.list_run_rows(profile, limit):
            mem.setdefault(row["id"], {"id": row["id"], "profile": row["profile"], "kind": row["kind"], "dry_run": bool(row["dry_run"]),
                                       "status": row["status"], "detail": row["detail"] or ""})
        return list(mem.values())[:limit]

    # ---- start / stop -------------------------------------------------------------- #
    def start(self, profiles: list[str] | str, kind: Kind = "all", dry_run: bool = True, confirm_live: bool = False) -> list[Run]:
        self.refresh_settings()
        if profiles == "all":
            names = [p.name for p in self.s.profiles if p.enabled]
        else:
            names = list(dict.fromkeys(profiles))
        if not names:
            raise RunRejected("no profiles selected")
        plan: list[str] = []
        for n in names:  # validate EVERYTHING first so a bad entry doesn't leave half the batch started
            try:
                prof = self.s.get_profile(n)
            except ConfigError as e:
                raise RunRejected(str(e), 404) from e
            if not prof.enabled:
                raise RunRejected(f"profile '{n}' is disabled", 409)
            if self.active_for(n):
                raise RunRejected(f"profile '{n}' already has a run in progress", 409)
            try:
                self.s.credentials(prof)
                self.s.load_profile_data(prof)
            except ConfigError as e:
                raise RunRejected(f"'{n}': {e}", 422) from e
            if not dry_run:
                if not confirm_live:
                    raise RunRejected("live runs need confirm_live=true", 400)
                if not self.s.apply_allowed(prof):
                    raise RunRejected(f"'{n}' is not approved for live applying (set approved on the profile first)", 409)
            plan.append(n)
        out = []
        for n in plan:
            run = Run(uuid.uuid4().hex[:12], n, kind, dry_run)
            self.runs[run.id] = run
            self.repo.insert_run(run.id, n, kind, dry_run, "queued")
            run.task = asyncio.create_task(self._execute(run), name=f"run-{n}-{run.id}")
            out.append(run)
        return out

    async def _execute(self, run: Run) -> None:
        CURRENT_PROFILE.set(run.profile)
        RUN_DRY_RUN.set(run.dry_run)
        mode = "DRY-RUN" if run.dry_run else "LIVE"
        try:
            self.bus.publish(run.profile, "run", f"Run started ({run.kind}, {mode})", {"run_id": run.id, "status": "queued"})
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
                         {"run_id": run.id, "status": status}, "ERROR" if status == "failed" else "INFO")

    def note_challenge(self, profile: str, solved: bool = False) -> None:
        r = self.active_for(profile)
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

    async def stop_profile(self, profile: str) -> bool:
        r = self.active_for(profile)
        if not r:
            return False
        await self.stop(r.id)
        return True

    async def shutdown(self) -> None:
        tasks = [r.task for r in self.runs.values() if r.task and not r.task.done()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
