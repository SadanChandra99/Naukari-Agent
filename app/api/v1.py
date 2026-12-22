"""Versioned REST + SSE API (/api/v1) used by the web UI.

Auth: `Authorization: Bearer <API_TOKEN>` (SSE/EventSource can't set headers, so `?token=` is accepted too).
Secrets (Naukri password, cookies, tokens) are never returned by any endpoint.
"""
from __future__ import annotations

import asyncio
import csv
import hmac
import io
import json
import os
import re
import sys
import tempfile
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any, Literal

import yaml
from fastapi import APIRouter, Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app import __version__
from app.config import Settings
from app.db.repository import Repository
from app.errors import ConfigError
from app.onboarding.cv_extract import extract_cv
from app.onboarding.watcher import Onboarder
from app.profile_store import ProfileParams, ProfileStore, params_schema, safe_name, set_field
from app.runtime.events import EventBus
from app.runtime.manager import RunManager, RunRejected
from app.scheduler import AgentScheduler

MAX_CV_BYTES = 5 * 1024 * 1024
RATE_LIMIT = (600, 60)  # requests per seconds window, per client


class CreateProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    display_name: str = Field("", max_length=100)
    params: ProfileParams | None = None


class Credentials(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=200, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    password: str = Field(min_length=1, max_length=200)


class StartRuns(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profiles: list[str] | Literal["all"]
    kind: Literal["update", "search", "apply", "cycle", "all"] = "all"
    dry_run: bool = True
    confirm_live: bool = False


class CustomAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    match: str = Field(min_length=2, max_length=200)
    answer: str = Field(min_length=1, max_length=500)


class ScheduleBody(BaseModel):
    profiles: list[str]


def selfcheck(settings: Settings) -> list[dict[str, Any]]:
    """Startup/diagnostics: what is missing that would make runs fail."""
    import httpx

    checks: list[dict[str, Any]] = []
    cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or {"darwin": "~/Library/Caches/ms-playwright", "win32": "~/AppData/Local/ms-playwright"}
                 .get(sys.platform, "~/.cache/ms-playwright")).expanduser()
    chromium = bool(list(cache.glob("chromium*"))) if cache.exists() else False
    checks.append({"name": "Chromium browser", "ok": chromium, "fix": "run: python -m playwright install chromium"})
    prov = settings.llm.provider
    if prov == "ollama" or "ollama" in settings.llm.fallback_chain:
        try:
            ok = httpx.get(settings.llm.ollama.base_url + "/api/tags", timeout=2).status_code == 200
        except Exception:  # noqa: BLE001
            ok = False
        checks.append({"name": "Ollama (local AI)", "ok": ok, "fix": "install from https://ollama.com and start it, or choose another LLM"})
    for p in ("groq", "gemini"):
        if prov == p or p in settings.llm.fallback_chain:
            env = getattr(settings.llm, p).api_key_env
            checks.append({"name": f"{p} API key", "ok": bool(os.environ.get(env)), "fix": f"set {env} in .env"})
    return checks


def create_v1(settings: Settings, scheduler: AgentScheduler, repo: Repository, bus: EventBus, manager: RunManager,
              token: str, static_dir: Path | None = None, lifespan: Any = None) -> FastAPI:
    store = ProfileStore(settings.profiles_dir)

    def auth(request: Request, authorization: str = Header(default=""), token_q: str = Query("", alias="token")) -> None:
        supplied = authorization.removeprefix("Bearer ").strip() or token_q
        if not hmac.compare_digest(supplied.encode(), token.encode()):
            raise HTTPException(401, "invalid or missing token")

    app = FastAPI(title="Naukri Agent API", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json", lifespan=lifespan)
    origins = [o for o in os.environ.get("CORS_ORIGINS", "http://localhost:5742,http://127.0.0.1:5742").split(",") if o]
    app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["*"], allow_headers=["*"])

    hits: dict[str, deque[float]] = defaultdict(deque)

    @app.middleware("http")
    async def rate_limit(request: Request, call_next):  # noqa: ANN001
        if request.url.path.startswith("/api/v1") and not request.url.path.endswith("/events"):
            q = hits[request.client.host if request.client else "?"]
            now = time.monotonic()
            while q and now - q[0] > RATE_LIMIT[1]:
                q.popleft()
            if len(q) >= RATE_LIMIT[0]:
                return Response("rate limit exceeded", status_code=429)
            q.append(now)
        return await call_next(request)

    @app.exception_handler(ConfigError)
    async def config_error(_: Request, e: ConfigError) -> Response:
        return Response(json.dumps({"detail": str(e)}), status_code=422, media_type="application/json")

    api = APIRouter(prefix="/api/v1")
    prot = APIRouter(dependencies=[Depends(auth)])

    def need(name: str) -> str:
        n = safe_name(name)
        if not store.exists(n):
            raise HTTPException(404, f"unknown profile '{name}'")
        return n

    def card(name: str) -> dict[str, Any]:
        r = store.read(name)
        return {"name": name, "display_name": r["display_name"], "status": manager.status_of(name),
                "paused": name in scheduler.paused_profiles, "values": r["values"], "defaulted": r["defaulted"],
                "credentials": store.credentials_status(name), "stats": repo.profile_stats(name),
                "dry_run_only": not settings.apply_allowed(settings.get_profile(name)) if any(p.name == name for p in settings.profiles) else True}

    # ---- public ---------------------------------------------------------------- #
    @api.get("/health")
    async def health() -> dict:
        return {"status": "ok", "version": __version__}

    # ---- system ----------------------------------------------------------------- #
    @prot.get("/version")
    async def version() -> dict:
        return {"version": __version__, "env": settings.app_env, "max_parallel_profiles": settings.runtime.max_parallel_profiles}

    @prot.get("/system/check")
    async def system_check() -> list[dict]:
        return await asyncio.to_thread(selfcheck, settings)

    @prot.get("/schema/params")
    async def schema() -> list[dict]:
        return params_schema()

    # ---- profiles ----------------------------------------------------------------- #
    @prot.get("/profiles")
    async def profiles() -> list[dict]:
        manager.refresh_settings()
        names = sorted(p.name for p in settings.profiles if store.exists(p.name))
        return [card(n) for n in names]

    @prot.post("/profiles", status_code=201)
    async def create_profile(body: CreateProfile) -> dict:
        store.create(body.name, body.display_name, body.params)
        manager.refresh_settings()
        return card(safe_name(body.name))

    async def _save_upload(file: UploadFile, directory: Path) -> Path:
        ext = Path(file.filename or "").suffix.lower()
        if ext not in (".pdf", ".docx"):
            raise HTTPException(415, "upload a .pdf or .docx resume")
        data = await file.read(MAX_CV_BYTES + 1)
        if len(data) > MAX_CV_BYTES:
            raise HTTPException(413, "resume is larger than 5 MB")
        directory.mkdir(parents=True, exist_ok=True)
        dest = directory / re.sub(r"[^A-Za-z0-9._-]+", "_", Path(file.filename or "cv").name)
        dest.write_bytes(data)
        return dest

    @prot.post("/cv/preview")
    async def cv_preview(file: UploadFile = File(...)) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            path = await _save_upload(file, Path(tmp))
            try:
                ex = await extract_cv(path, None)
            except Exception as e:  # noqa: BLE001
                raise HTTPException(422, str(e)) from e
        d = ex.data
        return {"name": d["name"], "email": d["email"], "phone": d["phone"], "location": d["location"],
                "total_experience_years": d["total_experience_years"], "current_role": d["current_role"],
                "current_company": d["current_company"], "skills": [s["name"] for s in d["skills"][:20]],
                "keywords": list(dict.fromkeys(r["title"] for r in d["experience"] if r.get("title")))[:3],
                "low_confidence": ex.low_confidence}

    @prot.post("/profiles/from-cv", status_code=201)
    async def profile_from_cv(file: UploadFile = File(...), name: str = Form("")) -> dict:
        inbox = Path(settings.onboarding.inbox_dir)
        path = await _save_upload(file, inbox)
        ob = Onboarder(settings, None, scheduler.agent.notifier, naukri=False)
        rep = await ob.process(path)
        if rep["state"] == "duplicate":
            raise HTTPException(409, "this resume was already imported")
        if rep["state"] == "error" or not rep.get("user"):
            raise HTTPException(422, "; ".join(rep["errors"]) or "could not read the resume")
        manager.refresh_settings()
        return card(rep["user"])

    @prot.get("/profiles/{name}")
    async def get_profile(name: str) -> dict:
        manager.refresh_settings()
        return card(need(name))

    @prot.put("/profiles/{name}")
    async def update_profile(name: str, params: ProfileParams) -> dict:
        n = need(name)
        store.update(n, params)
        manager.refresh_settings()  # takes effect on the next run, no restart
        return card(n)

    @prot.delete("/profiles/{name}")
    async def delete_profile(name: str) -> dict:
        n = need(name)
        if manager.active_for(n):
            raise HTTPException(409, "stop the running job first")
        moved = store.delete(n)
        manager.refresh_settings()
        return {"deleted": n, "kept_as": moved.name}

    @prot.put("/profiles/{name}/credentials", status_code=204)
    async def set_credentials(name: str, body: Credentials) -> Response:
        store.set_credentials(need(name), body.email, body.password)
        from app.logging_setup import register_secret
        register_secret(body.password)
        manager.refresh_settings()
        return Response(status_code=204)

    @prot.post("/profiles/{name}/pause")
    async def pause_profile(name: str) -> dict:
        scheduler.paused_profiles.add(need(name))
        return {"paused": True}

    @prot.post("/profiles/{name}/resume")
    async def resume_profile(name: str) -> dict:
        scheduler.paused_profiles.discard(need(name))
        return {"paused": False}

    @prot.post("/profiles/{name}/reset-breaker")
    async def reset_breaker(name: str) -> dict:
        scheduler.agent.breaker_for(need(name)).reset()
        return {"ok": True}

    @prot.get("/profiles/{name}/stats")
    async def stats(name: str) -> dict:
        return repo.profile_stats(need(name))

    @prot.get("/profiles/{name}/logs")
    async def logs(name: str, lines: int = Query(200, ge=1, le=1000)) -> list[dict]:
        return bus.history(need(name), 0, lines)

    @prot.post("/profiles/{name}/custom-answers", status_code=201)
    async def add_custom_answer(name: str, body: CustomAnswer) -> dict:
        n = need(name)
        try:
            re.compile(body.match)
        except re.error as e:
            raise HTTPException(422, f"match is not a valid regex: {e}") from e
        path = store.folder(n) / "profile_data.yaml"
        text = path.read_text(encoding="utf-8")
        items = (yaml.safe_load(text) or {}).get("custom_answers") or []
        items.append({"match": body.match, "answer": body.answer})
        path.write_text(set_field(text, "custom_answers", items), encoding="utf-8")
        manager.refresh_settings()
        return {"custom_answers": len(items)}

    # ---- runs ------------------------------------------------------------------------ #
    @prot.post("/runs", status_code=202)
    async def start_runs(body: StartRuns) -> list[dict]:
        try:
            return [r.public() for r in manager.start(body.profiles, body.kind, body.dry_run, body.confirm_live)]
        except RunRejected as e:
            raise HTTPException(e.status, str(e)) from e

    @prot.get("/runs")
    async def list_runs(profile: str | None = None, limit: int = Query(50, ge=1, le=500)) -> list[dict]:
        return manager.list(profile, limit)

    @prot.get("/runs/{run_id}")
    async def get_run(run_id: str) -> dict:
        r = manager.runs.get(run_id)
        if r:
            return r.public()
        row = next((x for x in manager.list(None, 500) if x["id"] == run_id), None)
        if not row:
            raise HTTPException(404, "unknown run")
        return row

    @prot.post("/runs/{run_id}/stop")
    async def stop_run(run_id: str) -> dict:
        try:
            return (await manager.stop(run_id)).public()
        except RunRejected as e:
            raise HTTPException(e.status, str(e)) from e

    @prot.post("/profiles/{name}/stop")
    async def stop_profile(name: str) -> dict:
        return {"stopped": await manager.stop_profile(need(name))}

    # ---- scheduled (keep running) mode ---------------------------------------------------- #
    @prot.get("/schedule")
    async def get_schedule() -> dict:
        return scheduler.status()

    @prot.post("/schedule/start")
    async def schedule_start(body: ScheduleBody) -> dict:
        manager.refresh_settings()
        names = [need(n) for n in body.profiles]
        scheduler.set_profiles(names)
        scheduler.resume()
        scheduler.start()
        return scheduler.status()

    @prot.post("/schedule/stop")
    async def schedule_stop() -> dict:
        scheduler.stop()
        return scheduler.status()

    # ---- data -------------------------------------------------------------------------------- #
    @prot.get("/jobs")
    async def jobs(profile: str | None = None, status: str | None = None, limit: int = Query(200, ge=1, le=2000)) -> list[dict]:
        return repo.list_jobs(profile, status, limit)

    @prot.get("/jobs.csv")
    async def jobs_csv(profile: str | None = None, status: str | None = None) -> Response:
        rows = repo.list_jobs(profile, status, 5000)
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["profile", "title", "company", "location", "score", "status", "reason", "updated_at", "url"],
                           extrasaction="ignore")
        w.writeheader()
        for r in rows:  # neutralise spreadsheet formula injection from scraped text
            w.writerow({k: ("'" + str(v) if isinstance(v, str) and v[:1] in "=+-@" else v) for k, v in r.items()})
        return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=jobs.csv"})

    @prot.get("/qa")
    async def qa(profile: str | None = None, limit: int = Query(200, ge=1, le=2000)) -> list[dict]:
        return repo.list_qa(profile, limit)

    @prot.get("/events")
    async def events(request: Request, profile: str | None = None, after: int = 0) -> StreamingResponse:
        async def gen():
            yield ": connected\n\n"
            stream = bus.stream(profile, after)
            nxt: asyncio.Task | None = None
            try:
                while not await request.is_disconnected():
                    nxt = nxt or asyncio.ensure_future(stream.__anext__())
                    done, _ = await asyncio.wait({nxt}, timeout=15)
                    if not done:
                        yield ": keep-alive\n\n"
                        continue
                    ev = nxt.result()
                    nxt = None
                    yield f"id: {ev['id']}\nevent: {ev['type']}\ndata: {json.dumps(ev, default=str)}\n\n"
            except StopAsyncIteration:
                pass
            finally:
                if nxt:
                    nxt.cancel()
                await stream.aclose()
        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    api.include_router(prot)
    app.include_router(api)

    # ---- optional: serve the built frontend (single-port production mode) ---------------------- #
    if static_dir and (static_dir / "index.html").exists():
        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str) -> Response:
            f = (static_dir / path).resolve()
            if path and static_dir.resolve() in f.parents and f.is_file():
                return FileResponse(f)
            return FileResponse(static_dir / "index.html")
    return app
