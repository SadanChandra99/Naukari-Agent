"""Minimal FastAPI control plane. Everything except /health requires `Authorization: Bearer <API_TOKEN>`."""
from __future__ import annotations

import asyncio
import hmac
import os
from pathlib import Path
from typing import Literal

from fastapi import BackgroundTasks, Depends, FastAPI, Header, HTTPException, Query

from app.config import Settings
from app.db.repository import Repository
from app.logging_setup import tail_log
from app.scheduler import AgentScheduler


def create_app(settings: Settings, scheduler: AgentScheduler, repo: Repository, log_file: Path) -> FastAPI:
    token = os.environ.get(settings.api.token_env, "")
    if not token:
        raise RuntimeError(f"api.enabled=true but env var {settings.api.token_env} is empty; refusing to start")

    def auth(authorization: str = Header(default="")) -> None:
        supplied = authorization.removeprefix("Bearer ").strip()
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(401, "invalid or missing bearer token")

    app = FastAPI(title="Naukri Agent", version="1.0", docs_url=None, redoc_url=None, openapi_url=None)
    protected = [Depends(auth)]

    @app.get("/health")
    async def health() -> dict:
        return {"status": "ok", "env": settings.app_env, "scheduler_running": scheduler.running,
                "paused": scheduler.paused}

    @app.get("/status", dependencies=protected)
    async def status() -> dict:
        return {**scheduler.status(), "active_profile": settings.active_profile,
                "runs_today": {p: repo.runs_today(p) for p in scheduler.profiles}}

    @app.post("/agent/start", dependencies=protected)
    async def start() -> dict:
        scheduler.resume()
        scheduler.start()
        return scheduler.status()

    @app.post("/agent/stop", dependencies=protected)
    async def stop() -> dict:
        scheduler.stop()
        return scheduler.status()

    @app.post("/agent/pause", dependencies=protected)
    async def pause() -> dict:
        scheduler.pause()
        return scheduler.status()

    @app.post("/agent/resume", dependencies=protected)
    async def resume() -> dict:
        scheduler.resume()
        return scheduler.status()

    @app.post("/agent/reset-breaker", dependencies=protected)
    async def reset_breaker() -> dict:
        [scheduler.agent.breaker_for(p).reset() for p in scheduler.profiles]
        return scheduler.status()

    @app.post("/run", dependencies=protected)
    async def run_now(bg: BackgroundTasks, kind: Literal["update", "search", "apply", "cycle", "all"] = "all",
                      profile: str | None = None) -> dict:
        if profile:
            settings.get_profile(profile)  # validates
        if scheduler.is_busy(profile or scheduler.profiles[0]):
            raise HTTPException(409, "a run is already in progress for this profile")
        bg.add_task(scheduler.run_now, kind, profile)
        return {"accepted": True, "kind": kind, "profile": profile or scheduler.profiles[0]}

    @app.get("/logs", dependencies=protected)
    async def logs(n: int = Query(100, ge=1, le=1000)) -> list[dict]:
        return await asyncio.to_thread(tail_log, log_file, n)

    @app.get("/jobs", dependencies=protected)
    async def jobs(status: str | None = None, profile: str | None = None, limit: int = Query(100, ge=1, le=1000)) -> list[dict]:
        return repo.list_jobs(profile, status, limit)

    @app.get("/qa", dependencies=protected)
    async def qa(profile: str | None = None, limit: int = Query(100, ge=1, le=1000)) -> list[dict]:
        return repo.list_qa(profile, limit)

    @app.post("/profile/active", dependencies=protected)
    async def set_active(name: str) -> dict:
        settings.get_profile(name)
        settings.active_profile = name
        scheduler.set_profiles([name])
        return {"active_profile": name}

    return app
