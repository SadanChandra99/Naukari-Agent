"""CLI entrypoint:  python -m app [options]

  python -m app                          # daemon: scheduler (+ control API if api.enabled)
  python -m app --once all               # one pass (cron / GitHub Actions / Cloud Run Jobs), then exit
  python -m app --once search --profile me --profile friend    # several profiles in sequence
  python -m app --check                  # validate config + profile data and exit
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from datetime import datetime

from app import __version__
from app.agent import Agent
from app.ai.provider import build_provider
from app.config import Settings, load_settings
from app.db.repository import Repository
from app.errors import ConfigError
from app.logging_setup import register_secret, setup_logging
from app.notify import Notifier
from app.scheduler import AgentScheduler, within_active_window

log = logging.getLogger("app.main")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m app", description="Naukri automation AI agent")
    p.add_argument("--config", help="path to config.yaml (default: $CONFIG_FILE or config/config.yaml)")
    p.add_argument("--profile", action="append", help="profile name(s); repeatable or comma-separated; 'all' = every enabled")
    p.add_argument("--once", choices=["update", "search", "apply", "cycle", "all"], help="run one pass and exit")
    p.add_argument("--force", action="store_true", help="with --once: ignore active hours / daily run cap")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", dest="dry_run", action="store_true", default=None, help="never submit applications")
    mode.add_argument("--live", dest="dry_run", action="store_false", help="really apply (overrides config dry_run)")
    p.add_argument("--headed", action="store_true", help="show the browser (local only)")
    p.add_argument("--check", action="store_true", help="validate configuration and exit")
    p.add_argument("--llm-test", action="store_true", help="send a test question to the configured LLM chain and exit")
    p.add_argument("--version", action="version", version=__version__)
    return p.parse_args(argv)


def apply_cli_overrides(s: Settings, args: argparse.Namespace) -> None:
    if args.dry_run is not None:
        s.search.dry_run = args.dry_run
        for prof in s.profiles:
            prof.search.pop("dry_run", None)  # CLI beats per-profile config
    if args.headed:
        if s.app_env == "cloud":
            raise ConfigError("--headed is not allowed with APP_ENV=cloud")
        s.browser.headless = False


async def run(args: argparse.Namespace) -> int:
    settings = load_settings(args.config)
    apply_cli_overrides(settings, args)
    log_file = setup_logging(settings.storage)
    profiles = settings.profiles_to_run(args.profile)
    for p in profiles:  # make sure secrets can never reach the logs
        try:
            register_secret(settings.credentials(p)[1])
        except ConfigError:
            pass
    log.info("starting naukri-agent %s", __version__, extra={"ctx": {
        "env": settings.app_env, "profiles": [p.name for p in profiles], "headless": settings.browser.headless,
        "llm": settings.llm.provider, "dry_run": settings.search.dry_run}})

    if args.check:
        for p in profiles:
            data = settings.load_profile_data(p)
            settings.credentials(p)
            print(f"OK profile '{p.name}': {data.name}, {data.total_experience_years} yrs, {len(data.skills)} skills")
            if dflt := data.defaulted_fields():
                print(f"   NOTE '{p.name}': using defaults for {', '.join(dflt)} (CTC {data.current_ctc_lpa}/{data.expected_ctc_lpa} LPA, "
                      f"notice {data.notice_period_days}d, relocate {data.willing_to_relocate}). Change: python scripts/set_answers.py {p.name}")
            if not settings.apply_allowed(p):
                print(f"   NOTE '{p.name}': dry-run only (not approved, or TODO(user) left in profile_data.yaml)")
        from app.context import load_context
        ctx = load_context(settings.context_file, settings.context_max_chars)
        print(f"OK context: {ctx.path or 'none'} ({len(ctx.full_text)} chars, LLM brief {len(ctx.llm_brief)} chars)")
        print(f"OK config ({settings.app_env}); db={settings.storage.db_path}; llm={settings.llm.provider}")
        return 0

    if settings.llm.provider == "ollama" or "ollama" in settings.llm.fallback_chain:
        from app.ai.ollama_manager import ensure_ollama
        await asyncio.to_thread(ensure_ollama, settings.llm.ollama.base_url, settings.llm.ollama.model)
    llm = build_provider(settings.llm)
    if args.llm_test:
        return await llm_test(llm, settings, profiles)
    repo = Repository(settings.storage.db_path, settings.schedule.timezone)
    agent = Agent(settings, repo, Notifier(settings.notify), llm)
    scheduler = AgentScheduler(settings, agent, repo, [p.name for p in profiles])

    try:
        if args.once:
            return await run_once(settings, scheduler, repo, profiles, args)
        return await run_daemon(settings, scheduler, repo, log_file)
    finally:
        await llm.aclose()
        repo.close()


async def llm_test(llm, settings: Settings, profiles) -> int:
    """End-to-end LLM check using the real profile data and the same JSON contract the Q&A agent uses."""
    from app.ai.qa_agent import LLM_SYSTEM
    data = settings.load_profile_data(profiles[0])
    prompt = (f"CANDIDATE DATA:\n{data.llm_context()}\n\nQUESTION: Are you comfortable working in a hybrid "
              f"model from {data.location}?\nFIELD TYPE: radio\nOPTIONS: [\"Yes\", \"No\"]\n")
    try:
        reply = await llm.complete(LLM_SYSTEM, prompt, json_mode=True, max_tokens=150)
    except Exception as e:  # noqa: BLE001
        print(f"LLM FAILED ({settings.llm.provider} + fallbacks {settings.llm.fallback_chain}): {e}")
        return 1
    print(f"LLM OK via {llm.name}\nreply: {reply.strip()}")
    await llm.aclose()
    return 0


async def run_once(settings: Settings, scheduler: AgentScheduler, repo: Repository, profiles, args) -> int:
    code = 0
    for p in profiles:  # sequential on purpose: one browser at a time, looks more human
        if not args.force:
            if not within_active_window(settings.schedule, datetime.now(scheduler.tz)):
                log.info("outside active hours/days; skipping %s (use --force to override)", p.name)
                continue
            if repo.runs_today(p.name) >= settings.schedule.max_runs_per_day:
                log.info("daily run cap reached for %s; skipping", p.name)
                continue
        out = await scheduler.run_now(args.once, p.name)
        log.info("finished %s/%s ok=%s: %s", p.name, args.once, out.ok, out.detail)
        code = code or (0 if out.ok else 1)
    return code


async def run_daemon(settings: Settings, scheduler: AgentScheduler, repo: Repository, log_file) -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    scheduler.start()
    server_task = None
    if settings.api.enabled:
        import uvicorn

        from app.api.server import create_app
        app = create_app(settings, scheduler, repo, log_file)
        server = uvicorn.Server(uvicorn.Config(app, host=settings.api.host, port=settings.api.port,
                                               log_level="warning", lifespan="off"))
        # We own signal handling (older uvicorn: install_signal_handlers, newer: capture_signals).
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        server.capture_signals = contextlib.nullcontext  # type: ignore[method-assign]
        server_task = asyncio.create_task(server.serve())
        log.info("control API on http://%s:%s (GET /health)", settings.api.host, settings.api.port)

    await stop.wait()
    log.info("shutting down")
    scheduler.stop()
    if server_task:
        server.should_exit = True
        await server_task
    return 0


def cli() -> None:
    try:
        sys.exit(asyncio.run(run(parse_args())))
    except ConfigError as e:
        print(f"configuration error: {e}", file=sys.stderr)
        sys.exit(2)
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    cli()
