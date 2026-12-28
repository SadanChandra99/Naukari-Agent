"""Web backend entrypoint:  python -m app.web   (what start-backend.sh runs)

One process: REST + SSE API, the parallel run manager, the (optional) scheduler, and - when `frontend/dist` exists - the
built UI on the same port. Binds to localhost unless WEB_HOST says otherwise.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import secrets
import sys
from pathlib import Path

from dotenv import load_dotenv

from app.agent import Agent
from app.ai.provider import build_provider
from app.api.v1 import create_v1, selfcheck
from app.config import load_settings
from app.db.repository import Repository
from app.logging_setup import register_secret, setup_logging
from app.notify import Notifier
from app.runtime.events import EventBus, EventLogHandler
from app.runtime.manager import RunManager
from app.scheduler import AgentScheduler

ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger("app.web")


def ensure_api_token(env_file: Path = ROOT / ".env", var: str = "API_TOKEN") -> str:
    """Use API_TOKEN if set; otherwise generate one and persist it in .env so restarts keep the same token."""
    load_dotenv(env_file, override=False)
    if os.environ.get(var):
        return os.environ[var]
    tok = secrets.token_urlsafe(24)
    with env_file.open("a", encoding="utf-8") as f:
        f.write(f"\n{var}={tok}\n")
    with contextlib.suppress(OSError):
        env_file.chmod(0o600)
    os.environ[var] = tok
    return tok


def make_llm(settings):  # noqa: ANN001, ANN201
    """Find Ollama (host / container / compose service) and a usable model, then build the provider."""
    if settings.llm.provider == "ollama" or "ollama" in settings.llm.fallback_chain:
        from app.ai.ollama_manager import choose_model, resolve_ollama_url
        settings.llm.ollama.base_url = resolve_ollama_url(settings.llm.ollama.base_url)
        settings.llm.ollama.model = choose_model(settings.llm.ollama.base_url, settings.llm.ollama.model)
    return build_provider(settings.llm)


def build_app():
    os.chdir(ROOT)  # config paths are relative to the repo root
    token = ensure_api_token()
    register_secret(token)
    settings = load_settings()
    setup_logging(settings.storage)
    bus = EventBus()
    logging.getLogger().addHandler(EventLogHandler(bus))
    llm = make_llm(settings)
    repo = Repository(settings.storage.db_path, settings.schedule.timezone)
    notifier = Notifier(settings.notify)
    agent = Agent(settings, repo, notifier, llm)
    scheduler = AgentScheduler(settings, agent, repo, [])
    manager = RunManager(settings, scheduler, repo, bus)

    @contextlib.asynccontextmanager
    async def lifespan(_app):  # noqa: ANN001
        bus.bind(asyncio.get_running_loop())
        for c in await asyncio.to_thread(selfcheck, settings):
            (log.info if c["ok"] else log.warning)("check %s: %s%s", c["name"], "ok" if c["ok"] else "MISSING", "" if c["ok"] else f" - {c['fix']}")
        if settings.llm.provider == "ollama" or "ollama" in settings.llm.fallback_chain:
            from app.ai.ollama_manager import ensure_ollama
            await asyncio.to_thread(ensure_ollama, settings.llm.ollama.base_url, settings.llm.ollama.model)
        manager.restore_auto()
        yield
        scheduler.stop()
        await manager.shutdown()
        await agent.llm.aclose()
        repo.close()

    async def reload_machine_settings() -> bool:
        """Apply what the user just saved on the Settings page without a restart. Returns True if a restart is still needed."""
        fresh = load_settings()
        old_tz = settings.schedule.timezone
        settings.llm, settings.browser = fresh.llm, fresh.browser
        settings.schedule.timezone = fresh.schedule.timezone
        old = agent.llm
        agent.llm = await asyncio.to_thread(make_llm, settings)
        if old is not None:
            with contextlib.suppress(Exception):
                await old.aclose()
        return fresh.schedule.timezone != old_tz

    return create_v1(settings, scheduler, repo, bus, manager, token, ROOT / "frontend" / "dist", lifespan, reload_machine_settings)


def main() -> int:
    import uvicorn

    if sys.platform == "win32":  # Playwright starts the browser as a subprocess: that needs the Proactor loop (the selector loop cannot)
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    host, port = os.environ.get("WEB_HOST", "127.0.0.1"), int(os.environ.get("WEB_PORT", "8742"))
    token = ensure_api_token()
    print(f"\n  Naukri Agent backend: http://{host}:{port}   (API docs: /api/docs)\n  Access token: {token}\n")
    uvicorn.run(build_app(), host=host, port=port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
