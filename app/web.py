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
    return build_provider(settings.llm, data_dir=settings.storage.data_dir, tz=settings.schedule.timezone)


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

    def _budget_notice(title: str, body: str) -> None:  # the Claude budget's one-per-day notices (80% used / limit reached) also go to the user's channels
        with contextlib.suppress(RuntimeError):
            asyncio.get_running_loop().create_task(notifier.notify("ai_budget", title, body))

    from app.ai.claude_cli import set_notice_hook
    set_notice_hook(_budget_notice)
    agent = Agent(settings, repo, notifier, llm)
    scheduler = AgentScheduler(settings, agent, repo, [])
    manager = RunManager(settings, scheduler, repo, bus)
    from app.runtime.activity import TRACKER
    from app.runtime.timeline import persist_hook
    TRACKER.attach(bus)
    bus.hooks.append(persist_hook(repo))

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
        agent.set_llm(await asyncio.to_thread(make_llm, settings))
        if old is not None:
            with contextlib.suppress(Exception):
                await old.aclose()
        return fresh.schedule.timezone != old_tz

    app = create_v1(settings, scheduler, repo, bus, manager, token, ROOT / "frontend" / "dist", lifespan, reload_machine_settings)

    async def graceful_stop() -> None:
        """Stop the schedule, cancel every run (each closes its own browser windows) and wait for that to finish."""
        scheduler.stop()
        await manager.shutdown()

    app.state.graceful_stop = graceful_stop
    return app


STOP_GRACE_SECONDS = 45  # keep below the container's stop_grace_period (docker-compose.yml: 60s)


def make_server(app, host: str, port: int):  # noqa: ANN001, ANN201
    """uvicorn server that, on SIGINT/SIGTERM (Ctrl+C, `docker/podman stop|down`), first stops all running work and closes the browsers,
    and only then shuts the web server down. A second signal quits immediately."""
    import uvicorn

    class GracefulServer(uvicorn.Server):
        _stopping = False

        def handle_exit(self, sig, frame) -> None:  # noqa: ANN001
            if self._stopping:  # second Ctrl+C: do not wait any longer
                self.force_exit = self.should_exit = True
                return
            self._stopping = True
            log.info("stop requested: stopping all runs and closing the browsers first (Ctrl+C again to quit at once)")
            self._loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._drain()))

        async def _drain(self) -> None:
            try:
                await asyncio.wait_for(app.state.graceful_stop(), timeout=STOP_GRACE_SECONDS)
                log.info("all runs stopped and browsers closed; shutting down")
            except Exception as e:  # noqa: BLE001
                log.warning("could not stop everything cleanly (%s); shutting down anyway", type(e).__name__)
            finally:
                self.should_exit = True

        async def serve(self, sockets=None) -> None:  # noqa: ANN001
            self._loop = asyncio.get_running_loop()
            await super().serve(sockets)

    # timeout_graceful_shutdown: open browser tabs holding the live-event stream must not keep the server (and the container) alive
    return GracefulServer(uvicorn.Config(app, host=host, port=port, log_level="warning", timeout_graceful_shutdown=5))


def main() -> int:
    if sys.platform == "win32":  # Playwright starts the browser as a subprocess: that needs the Proactor loop (the selector loop cannot)
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    host, port = os.environ.get("WEB_HOST", "127.0.0.1"), int(os.environ.get("WEB_PORT", "8742"))
    token = ensure_api_token()
    print(f"\n  Naukri Agent backend: http://{host}:{port}   (API docs: /api/docs)\n  Access token: {token}\n")
    make_server(build_app(), host, port).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
