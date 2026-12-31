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
from app.optimizer.plan import apply_plan, load_plan
from app.profile_store import ProfileParams, ProfileStore, params_schema, safe_name, set_field
from app.runtime.activity import TRACKER
from app.runtime.events import EventBus
from app.runtime.manager import RunManager, RunRejected
from app.runtime.why import explain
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
    platform: Literal["naukri", "linkedin"] = "naukri"


class AccountSettings(BaseModel):
    """Company-site account details + the Gmail address, saved in the user's private .env. Secrets are write-only."""
    model_config = ConfigDict(extra="forbid")
    values: dict[str, str] = {}
    secrets: dict[str, str] = {}
    clear: list[str] = []


class StartRuns(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profiles: list[str] | Literal["all"]
    kind: Literal["update", "search", "apply", "cycle", "all", "visibility", "linkedin", "both"] = "all"


class ApplyVisibility(BaseModel):
    model_config = ConfigDict(extra="forbid")
    headline: str | None = Field(None, max_length=250)
    summary: str | None = Field(None, max_length=1000)
    skills: list[str] | None = Field(None, max_length=30)
    keywords: list[str] | None = Field(None, max_length=15)


class AnswerQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str = Field(min_length=1, max_length=1000)
    remember: Literal["job", "always"] = "job"


class CustomAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    match: str = Field(min_length=2, max_length=200)
    answer: str = Field(min_length=1, max_length=500)


class AutoBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profiles: list[str] | Literal["all"]
    interval_minutes: int = Field(ge=1, le=24 * 60)  # real bounds (min 5) are enforced by the manager with a clear message
    kind: Literal["cycle", "all", "linkedin", "both"] = "cycle"


class ScheduleBody(BaseModel):
    profiles: list[str]


def selfcheck(settings: Settings) -> list[dict[str, Any]]:
    """Startup/diagnostics: what is missing that would make runs fail."""
    import httpx

    checks: list[dict[str, Any]] = []
    cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or {"darwin": "~/Library/Caches/ms-playwright", "win32": "~/AppData/Local/ms-playwright"}
                 .get(sys.platform, "~/.cache/ms-playwright")).expanduser()
    chromium = bool(list(cache.glob("chromium*"))) if cache.exists() else False
    if settings.browser.remote_url:  # the window opens on the user's own computer through the browser server started by start-container
        import socket
        from urllib.parse import urlsplit

        u = urlsplit(settings.browser.remote_url)
        try:
            with socket.create_connection((u.hostname or "", u.port or 80), timeout=2):
                reach = True
        except OSError:
            reach = False
        checks.append({"name": "Browser on your computer", "ok": reach, "fix": "start it with start-container (it opens the Chromium window on your desktop), or run scripts/browser_worker.py"})
    else:
        checks.append({"name": "Chromium browser", "ok": chromium, "fix": "run: python -m playwright install chromium"})
    prov = settings.llm.provider
    if prov == "ollama" or "ollama" in settings.llm.fallback_chain:
        try:
            ok = httpx.get(settings.llm.ollama.base_url + "/api/tags", timeout=2).status_code == 200
        except Exception:  # noqa: BLE001
            ok = False
        checks.append({"name": "Ollama (local AI)", "ok": ok, "fix": "install from https://ollama.com and start it, or choose another LLM"})
    if prov == "claude_cli" or "claude_cli" in settings.llm.fallback_chain:
        from app.ai.claude_cli import status as claude_status
        st = claude_status(settings.llm.claude_cli, settings.storage.data_dir, settings.schedule.timezone)
        checks.append({"name": "Claude CLI", "ok": st["mode"] != "missing",
                       "fix": "install Claude Code and run `claude` once to sign in; inside Docker/Podman start the bridge on your computer "
                              "(python scripts/claude_bridge.py) and put its address and token in Settings"})
    for p in ("groq", "gemini", "openai", "anthropic"):
        if prov == p or p in settings.llm.fallback_chain:
            env = getattr(settings.llm, p).api_key_env
            checks.append({"name": f"{p} API key", "ok": bool(os.environ.get(env)), "fix": f"set {env} in .env"})
    return checks


class SettingsBody(BaseModel):  # module level (see TeachBody)
    model_config = ConfigDict(extra="forbid")
    values: dict[str, Any] = {}
    secrets: dict[str, str] = {}


class TeachBody(BaseModel):  # module level: FastAPI cannot resolve a model defined inside a function (it would be read as a query parameter)
    model_config = ConfigDict(extra="forbid")
    job_id: str | None = None
    url: str | None = None


def _gmail_status(folder) -> str:  # noqa: ANN001
    """not_connected | connected | expired, for either way of reading the mailbox (saved browser session, or Google app password)."""
    from app.mail import method_for
    from app.teach.mailbox import _expired_path
    if not method_for(folder):
        return "not_connected"
    return "expired" if _expired_path(folder).exists() else "connected"


def _gmail_method(folder) -> str:  # noqa: ANN001
    from app.mail import method_for
    return method_for(folder)


def create_v1(settings: Settings, scheduler: AgentScheduler, repo: Repository, bus: EventBus, manager: RunManager,
              token: str, static_dir: Path | None = None, lifespan: Any = None, reload_settings: Any = None) -> FastAPI:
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
        by_platform = {p: repo.platform_stats(name, p) for p in ("naukri", "linkedin")}
        return {"name": name, "display_name": r["display_name"], "status": manager.status_of(name),
                "status_naukri": manager.status_of(name, "naukri"), "status_linkedin": manager.status_of(name, "linkedin"),
                "by_platform": by_platform,
                "why": (why := {p: explain(settings, manager, name, p, by_platform[p]) for p in ("naukri", "linkedin")}),
                "now": {p: TRACKER.now(settings, manager, name, p, why[p]) for p in ("naukri", "linkedin")},
                "today": {p: repo.today_counts(name, p) for p in ("naukri", "linkedin")},
                "gmail_connected": (store.folder(name) / "gmail_state.json").exists(),
                "gmail": {"status": _gmail_status(store.folder(name)), "method": _gmail_method(store.folder(name))},
                "paused": name in scheduler.paused_profiles, "values": r["values"], "defaulted": r["defaulted"],
                "credentials": store.credentials_status(name), "stats": repo.profile_stats(name)}

    # ---- public ---------------------------------------------------------------- #
    @api.get("/health")
    async def health() -> dict:
        return {"status": "ok", "version": __version__}

    # ---- system ----------------------------------------------------------------- #
    @prot.post("/system/quiesce")
    async def quiesce() -> dict:
        """Used by `naukri-agent stop`: end every run and the repeat schedule cleanly (browser windows closed) before the browser and container are stopped."""
        return await manager.quiesce()

    @prot.get("/version")
    async def version() -> dict:
        return {"version": __version__, "env": settings.app_env, "max_parallel_profiles": settings.runtime.max_parallel_profiles}

    @prot.get("/system/check")
    async def system_check() -> list[dict]:
        return await asyncio.to_thread(selfcheck, settings)

    # ---- machine settings (AI model, browser, time zone): edited in the UI, stored in the data dir ---- #
    @prot.get("/settings")
    async def get_settings() -> dict:
        from app import app_settings as ui
        from app.ai.claude_cli import status as claude_status
        from app.config import detect_timezone

        d = settings.storage.data_dir
        return {"values": {"llm.provider": settings.llm.provider, "llm.fallback_chain": settings.llm.fallback_chain,
                           "llm.ollama.base_url": settings.llm.ollama.base_url, "llm.ollama.model": settings.llm.ollama.model,
                           "llm.groq.model": settings.llm.groq.model, "llm.gemini.model": settings.llm.gemini.model,
                           "llm.openai.model": settings.llm.openai.model, "llm.anthropic.model": settings.llm.anthropic.model,
                           "llm.openai_compat.base_url": settings.llm.openai_compat.base_url,
                           "llm.openai_compat.model": settings.llm.openai_compat.model,
                           "llm.claude_cli.command": settings.llm.claude_cli.command, "llm.claude_cli.model": settings.llm.claude_cli.model,
                           "llm.claude_cli.bridge_url": settings.llm.claude_cli.bridge_url,
                           "llm.claude_cli.daily_limit": settings.llm.claude_cli.daily_limit,
                           "llm.claude_cli.max_parallel": settings.llm.claude_cli.max_parallel,
                           "llm.claude_cli.agent_share": settings.llm.claude_cli.agent_share,
                           "browser.headless": settings.browser.headless, "schedule.timezone": settings.schedule.timezone},
                "saved": sorted(ui.flat(d)), "secrets": ui.secrets_set(d), "detected_timezone": detect_timezone(),
                "claude_cli": claude_status(settings.llm.claude_cli, d, settings.schedule.timezone),
                "headless_locked": settings.app_env == "cloud" and os.environ.get("VNC") != "1"}

    @prot.put("/settings")
    async def put_settings(body: SettingsBody) -> dict:
        from app import app_settings as ui

        d = settings.storage.data_dir
        try:
            ui.save(d, body.values)
            ui.save_secrets(d, body.secrets)
            ui.export_secrets(d)
            restart = await reload_settings() if reload_settings else False
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        except ConfigError as e:
            raise HTTPException(422, str(e)) from e
        return {"restart_needed": bool(restart), **await get_settings()}

    @prot.post("/settings/llm/test")
    async def llm_test() -> dict:
        """One tiny real call through the saved AI settings, so the user can see that the chosen provider works (a Claude CLI call counts toward its daily limit)."""
        from app.ai.provider import build_provider

        try:
            llm = await asyncio.to_thread(build_provider, settings.llm, None, data_dir=settings.storage.data_dir, tz=settings.schedule.timezone)
            try:
                reply = await asyncio.wait_for(llm.complete("You are a terse assistant.", "Reply with exactly: OK"), timeout=150)
            finally:
                await llm.aclose()
        except Exception as e:  # noqa: BLE001 - shown to the user as text
            return {"ok": False, "provider": settings.llm.provider, "error": f"{type(e).__name__}: {e}"[:400]}  # noqa: E501
        from app.ai.claude_cli import status as claude_status
        return {"ok": True, "provider": settings.llm.provider, "reply": reply.strip()[:200],
                "claude_cli": claude_status(settings.llm.claude_cli, settings.storage.data_dir, settings.schedule.timezone)}

    @prot.delete("/settings/secrets/{name}", status_code=204)
    async def delete_secret(name: str) -> None:
        from app import app_settings as ui

        if name not in ui.SECRET_NAMES:
            raise HTTPException(404, "unknown key")
        ui.clear_secret(settings.storage.data_dir, name)
        if reload_settings:
            await reload_settings()

    @prot.get("/schema/params")
    async def schema() -> list[dict]:
        return params_schema()

    def _data(name: str):
        manager.refresh_settings()
        try:
            return settings.load_profile_data(settings.get_profile(safe_name(name)))
        except ConfigError as e:
            raise HTTPException(404, str(e)) from e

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
                "keywords": list(d.get("target_roles") or [])[:5],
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
        manager.refresh_settings()  # takes effect immediately, also for a run in progress (its next job), no restart
        repo.cache_clear(n)  # learned answers may contain the old values
        return card(n)

    @prot.delete("/profiles/{name}")
    async def delete_profile(name: str) -> dict:
        n = need(name)
        if manager.active_for(n):  # any site
            raise HTTPException(409, "stop the running job first")
        moved = store.delete(n)
        manager.refresh_settings()
        return {"deleted": n, "kept_as": moved.name}

    @prot.put("/profiles/{name}/credentials", status_code=204)
    async def set_credentials(name: str, body: Credentials) -> Response:
        store.set_credentials(need(name), body.email, body.password, body.platform)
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
    async def reset_breaker(name: str, platform: Literal["naukri", "linkedin"] | None = None) -> dict:
        """Clear the block timer of one site (or both when no platform is given)."""
        n = need(name)
        for p in ([platform] if platform else ["naukri", "linkedin"]):
            scheduler.agent.breaker_for(n + (":linkedin" if p == "linkedin" else "")).reset()
        return {"ok": True}

    @prot.get("/profiles/{name}/visibility")
    async def get_visibility(name: str) -> dict:
        """The latest visibility plan (run kind 'visibility' creates it) or {"plan": null}."""
        return {"plan": load_plan(store.folder(name)), "can_edit_skills": [s.name for s in _data(name).skills]}

    @prot.post("/profiles/{name}/visibility/apply")
    async def apply_visibility(name: str, body: ApplyVisibility) -> dict:
        """Save the chosen headline / summary / key skills / titles; the next profile update writes them to Naukri."""
        try:
            res = apply_plan(store.folder(name), _data(name), headline=body.headline, summary=body.summary,
                             skills=body.skills, keywords=body.keywords)
        except ConfigError as e:
            raise HTTPException(422, str(e)) from e
        manager.refresh_settings()
        return res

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

    # ---- Teach mode: the user shows how to fill a company application, the agent remembers it ------------ #
    teaching: dict[str, asyncio.Task] = {}

    @prot.post("/profiles/{name}/teach", status_code=202)
    async def teach(name: str, body: TeachBody) -> dict:
        """Open a visible browser on a company application page; record what the user answers and which buttons they press; save the
        answers as the user's own custom answers and the buttons as a per-site playbook. Nothing is submitted by the recorder."""
        n = need(name)
        if settings.browser.headless:
            raise HTTPException(409, "Teach mode needs a visible browser: set browser.headless to false (APP_ENV=local) and restart.")
        if n in teaching and not teaching[n].done():
            raise HTTPException(409, "a teach session is already open for this user")
        url = (body.url or "").strip()
        if not url and body.job_id:
            row = next(iter(repo._all("SELECT url, reason FROM jobs WHERE profile=? AND job_id=?", (n, body.job_id))), None)
            if row is None:
                raise HTTPException(404, "no such job")
            found = re.search(r"https?://\S+", (row["reason"] or "").split("|", 1)[-1])
            url = found.group(0) if found else row["url"]
        if not re.match(r"https?://", url):
            raise HTTPException(422, "give a job_id or an http(s) url")
        from app.teach.recorder import GLOBAL_OK, lessons_from, match_regex, record, save_playbook

        async def session() -> None:
            say = lambda msg: bus.publish(n, "teach", msg, {})  # noqa: E731
            try:
                prof = settings.get_profile(n)
                state = settings.linkedin_session_path(prof)
                events, host = await record(url, str(state), say)
                les = lessons_from(events)
                path = store.folder(n) / "profile_data.yaml"
                text = path.read_text(encoding="utf-8")
                items = (yaml.safe_load(text) or {}).get("custom_answers") or []
                for label, answer in les["answers"].items():
                    if GLOBAL_OK.search(label):  # facts about the person: every site
                        rx = match_regex(label)
                        items = [i for i in items if i.get("match") != rx] + [{"match": rx, "answer": answer}]
                path.write_text(set_field(text, "custom_answers", items), encoding="utf-8")
                save_playbook(store.folder(n), host, les["entry_clicks"], les["answers"])  # all answers, for this site
                manager.refresh_settings()
                say(f"Learned {len(les['answers'])} answers (for {host}) and {len(les['entry_clicks'])} button steps for {host or 'this site'}"
                    + (f" ({les['skipped_private']} private fields were not recorded)" if les["skipped_private"] else ""))
            except Exception as e:  # noqa: BLE001
                say(f"Teach mode failed: {type(e).__name__}: {str(e)[:160]}")
        teaching[n] = asyncio.create_task(session(), name=f"teach-{n}")
        return {"started": True, "url": url}

    @prot.post("/profiles/{name}/connect-gmail", status_code=202)
    async def connect_gmail_endpoint(name: str) -> dict:
        """Open a visible window so the user signs in to Gmail once; the session is saved for reading company verification emails."""
        n = need(name)
        if settings.browser.headless:
            raise HTTPException(409, "needs a visible browser: set browser.headless to false (APP_ENV=local) and restart.")
        if n in teaching and not teaching[n].done():
            raise HTTPException(409, "a browser window for this user is already open")
        from app.teach.mailbox import connect_gmail

        async def go() -> None:
            say = lambda msg: bus.publish(n, "teach", msg, {})  # noqa: E731
            try:
                ok = await connect_gmail(store.folder(n), say)
                say("Gmail connected: verification emails will be opened automatically." if ok else "Gmail was not connected (the window was closed or timed out).")
            except Exception as e:  # noqa: BLE001
                say(f"Gmail connect failed: {type(e).__name__}: {str(e)[:160]}")
        teaching[n] = asyncio.create_task(go(), name=f"gmail-{n}")
        return {"started": True}

    @prot.get("/profiles/{name}/gmail")
    async def gmail_status(name: str) -> dict:
        """connected | not_connected | expired (the saved Gmail session was signed out, or the app password was refused), and which way is set up."""
        folder = store.folder(need(name))
        method = _gmail_method(folder)
        return {"connected": method != "", "status": _gmail_status(folder), "method": method}

    @prot.post("/profiles/{name}/test-gmail")
    async def test_gmail(name: str) -> dict:
        """Find the newest email of the last day and report only its subject and sender (never the body). Read-only."""
        from app.mail import MailError, reader_for
        n = need(name)
        folder = store.folder(n)
        method = _gmail_method(folder)
        if not method:
            return {"ok": False, "status": "not_connected", "error": "Gmail is not connected: use Connect Gmail, or fill in the Gmail address and app password."}
        try:
            if method == "imap":
                reader = reader_for(folder, None)
                got = await asyncio.wait_for(reader.latest_summary(), 60)
            else:
                from playwright.async_api import async_playwright

                from app.naukri.browser import launch_browser
                async with async_playwright() as pw:
                    browser = await launch_browser(pw, headless=settings.browser.headless, args=["--disable-blink-features=AutomationControlled"])
                    try:
                        got = await asyncio.wait_for(reader_for(folder, browser).latest_summary(), 90)
                    finally:
                        await browser.close()
        except MailError as e:
            return {"ok": False, "status": _gmail_status(folder), "error": str(e)[:300]}
        except Exception as e:  # noqa: BLE001 - shown to the user as text
            return {"ok": False, "status": _gmail_status(folder), "error": f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"[:300]}
        return {"ok": True, "status": _gmail_status(folder), "latest": got, "method": method,
                "message": "Gmail can be read." + ("" if got else " (No email in the last day, but the mailbox opened fine.)")}

    @prot.get("/profiles/{name}/accounts")
    async def get_accounts(name: str) -> dict:
        return store.account_settings(need(name))

    @prot.put("/profiles/{name}/accounts")
    async def put_accounts(name: str, body: AccountSettings) -> dict:
        n = need(name)
        try:
            store.set_account_settings(n, body.values, body.secrets, body.clear)
        except ConfigError as e:
            raise HTTPException(422, str(e)) from e
        return store.account_settings(n)

    # ---- "Needs your input": questions the agent would not guess ---------------------------------- #
    @prot.get("/questions")
    async def list_questions(profile: str | None = None, status: Literal["open", "answered", "skipped"] | None = "open") -> dict:
        rows = repo.list_pending(safe_name(profile) if profile else None, status)
        return {"open": repo.count_pending(), "questions": rows}

    @prot.post("/questions/{qid}/answer")
    async def answer_question(qid: int, body: AnswerQuestion) -> dict:
        """Answer once. remember='job' keeps it for this job only; remember='always' also saves a permanent custom answer for exactly this
        question. The job goes back to the queue and is applied on the next run."""
        q = repo.get_pending(qid)
        if q is None or q["status"] != "open":
            raise HTTPException(404, "no open question with that id")
        if q["options"] and body.answer not in q["options"]:
            raise HTTPException(422, f"choose one of: {', '.join(q['options'])}")
        if body.remember == "always":
            n = need(q["profile"])
            path = store.folder(n) / "profile_data.yaml"
            text = path.read_text(encoding="utf-8")
            items = (yaml.safe_load(text) or {}).get("custom_answers") or []
            items.append({"match": "^\\s*" + re.escape(q["question"].strip()) + "\\s*$", "answer": body.answer})
            path.write_text(set_field(text, "custom_answers", items), encoding="utf-8")
            manager.refresh_settings()
        repo.resolve_pending(qid, "answered", body.answer, body.remember)
        if repo.open_pending_for_job(q["profile"], q["job_id"]) == 0:  # every question of this job is answered: try it again
            repo.set_job_status(q["profile"], q["job_id"], "queued", "re-queued after you answered")
        return {"requeued": repo.open_pending_for_job(q["profile"], q["job_id"]) == 0}

    @prot.post("/questions/{qid}/skip")
    async def skip_question(qid: int) -> dict:
        q = repo.get_pending(qid)
        if q is None or q["status"] != "open":
            raise HTTPException(404, "no open question with that id")
        repo.resolve_pending(qid, "skipped")
        repo.set_job_status(q["profile"], q["job_id"], "skipped", "you chose to skip this job")
        for other in repo.list_pending(q["profile"], "open"):  # the job is dropped: its other questions are moot
            if other["job_id"] == q["job_id"]:
                repo.resolve_pending(other["id"], "skipped")
        return {"skipped": True}

    # ---- runs ------------------------------------------------------------------------ #
    @prot.post("/runs", status_code=202)
    async def start_runs(body: StartRuns) -> list[dict]:
        try:
            return [r.public() for r in manager.start(body.profiles, body.kind)]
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
    async def stop_profile(name: str, platform: Literal["naukri", "linkedin"] | None = None) -> dict:
        """Stop this user's run on one site, or on every site when no platform is given."""
        return {"stopped": await manager.stop_profile(need(name), platform)}

    # ---- repeat schedule (UI "run again every N minutes") ------------------------------------- #
    @prot.get("/auto")
    async def get_auto() -> dict:
        return manager.auto_status()

    @prot.post("/auto/start")
    async def auto_start(body: AutoBody) -> dict:
        try:
            return manager.start_auto(body.profiles, body.interval_minutes, body.kind)
        except RunRejected as e:
            raise HTTPException(e.status, str(e)) from e

    @prot.post("/auto/stop")
    async def auto_stop() -> dict:
        manager.stop_auto()
        return manager.auto_status()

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
    async def jobs(profile: str | None = None, status: str | None = None, platform: Literal["naukri", "linkedin"] | None = None,
                   limit: int = Query(200, ge=1, le=2000), reason_code: str | None = None, q: str = "", offset: int = Query(0, ge=0)) -> list[dict]:
        if reason_code or q or offset:
            return repo.search_jobs(profile, platform, status, reason_code, q, None, limit, offset)["jobs"]
        return repo.list_jobs(profile, status, limit, platform)

    @prot.get("/jobs.csv")
    async def jobs_csv(profile: str | None = None, status: str | None = None, platform: Literal["naukri", "linkedin"] | None = None) -> Response:
        rows = repo.list_jobs(profile, status, 5000, platform)
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=["profile", "platform", "title", "company", "location", "score", "status", "reason", "updated_at", "url"],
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
                    await asyncio.gather(nxt, return_exceptions=True)  # let the cancelled read finish, or aclose() finds the generator still running
                try:
                    await stream.aclose()
                except RuntimeError:  # already closing: nothing left to clean up
                    pass
        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    from app.api.dashboard import register as register_dashboard
    register_dashboard(prot, settings, repo, manager, store, scheduler, need, _gmail_status)

    api.include_router(prot)
    app.include_router(api)

    # ---- optional: serve the built frontend (single-port production mode) ---------------------- #
    if static_dir and (static_dir / "index.html").exists():
        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str) -> Response:
            f = (static_dir / path).resolve()
            if path and static_dir.resolve() in f.parents and f.is_file():
                if f.parent.name == "assets":  # file names carry a content hash: safe to keep for a long time
                    return FileResponse(f, headers={"Cache-Control": "public, max-age=31536000, immutable"})
                return FileResponse(f, headers={"Cache-Control": "no-cache"})
            # index.html names the current JS bundle: always re-check it, or a browser keeps showing the old UI after an update
            return FileResponse(static_dir / "index.html", headers={"Cache-Control": "no-cache"})
    return app
