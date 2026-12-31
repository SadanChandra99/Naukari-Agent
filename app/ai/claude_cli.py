"""LLM provider that uses the user's own Claude CLI (no API key), with a DAILY CALL LIMIT so a busy run can not eat the whole subscription.

Two ways to reach the CLI:
* local:  the `claude` binary on the machine the agent runs on (running natively, not in a container);
* bridge: scripts/claude_bridge.py running on the host, for an agent inside Docker/Podman (the container has no `claude` or login).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from app.ai import claude_run
from app.ai.provider import LLMProvider
from app.config import ClaudeCliCfg
from app.errors import LLMError, LLMUnavailable

log = logging.getLogger(__name__)
LIMIT_COOLDOWN_SECONDS = 600  # after the CLI says "usage limit", stop calling it for 10 minutes
USAGE_FILE = "claude_cli_usage.json"


class DailyBudget:
    """Calls made today, kept in <data_dir>/claude_cli_usage.json so a restart does not reset the count. A new day (in the user's time zone)
    starts again at 0. limit 0 = unlimited."""

    def __init__(self, path: Path | None, tz: str = "UTC") -> None:
        self.path = path
        try:
            self.tz = ZoneInfo(tz or "UTC")
        except Exception:  # noqa: BLE001
            self.tz = ZoneInfo("UTC")
        self._day, self._n = "", 0

    def _today(self) -> str:
        return datetime.now(self.tz).strftime("%Y-%m-%d")

    def _load(self) -> tuple[str, int]:
        if self.path is not None:
            try:
                d = json.loads(self.path.read_text())
                return str(d.get("day", "")), int(d.get("calls", 0))
            except (OSError, ValueError, TypeError):
                return "", 0
        return self._day, self._n

    def used(self) -> int:
        day, n = self._load()
        return n if day == self._today() else 0

    def take(self) -> int:
        """Count one call; returns the number used today including this one."""
        n = self.used() + 1
        day = self._today()
        self._day, self._n = day, n
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"day": day, "calls": n}))
                tmp.replace(self.path)
            except OSError:
                log.warning("could not save the Claude CLI usage count")
        return n


def usage_path(data_dir: str | os.PathLike[str] | None) -> Path | None:
    return Path(data_dir) / USAGE_FILE if data_dir else None


def status(cfg: ClaudeCliCfg, data_dir: str | os.PathLike[str] | None, tz: str, env: dict[str, str] | None = None) -> dict:
    """What the Settings page and the setup check show: where the CLI is, and how much of today's allowance is used."""
    env = env if env is not None else dict(os.environ)
    exe = None if cfg.bridge_url else claude_run.find(cfg.command)
    mode = "bridge" if cfg.bridge_url else ("local" if exe else "missing")
    return {"mode": mode, "path": exe or "", "used_today": DailyBudget(usage_path(data_dir), tz).used(), "daily_limit": cfg.daily_limit,
            "bridge_token_set": bool(env.get(cfg.api_key_env))}


class ClaudeCliProvider(LLMProvider):
    name = "claude_cli"

    def __init__(self, cfg: ClaudeCliCfg, token: str = "", budget: DailyBudget | None = None) -> None:
        self.cfg, self.token = cfg, token
        self.budget = budget or DailyBudget(None)
        self._sem = asyncio.Semaphore(max(1, cfg.max_parallel))
        self._cool_until = 0.0
        self._client: httpx.AsyncClient | None = None

    async def complete(self, system: str, prompt: str, *, json_mode: bool = False,
                       temperature: float = 0.1, max_tokens: int = 512) -> str:
        # temperature / max_tokens: the Claude CLI has no flags for them, so they are ignored
        if time.time() < self._cool_until:
            raise LLMUnavailable("Claude CLI is cooling down after hitting its usage limit")
        limit = self.cfg.daily_limit
        if limit and self.budget.used() >= limit:
            raise LLMUnavailable(f"Claude CLI daily limit reached ({limit} calls today); it continues tomorrow, or raise the limit in Settings")
        if json_mode:
            system = (system + "\n\n" if system else "") + "Reply with a single JSON object only: no other text, no code fences."
        async with self._sem:
            if limit and self.budget.used() >= limit:  # another call may have used the last one while we waited
                raise LLMUnavailable(f"Claude CLI daily limit reached ({limit} calls today)")
            self.budget.take()
            try:
                if self.cfg.bridge_url:
                    return await self._via_bridge(system, prompt)
                return await claude_run.run(self.cfg.command, self.cfg.model, system, prompt, timeout=max(30.0, self.cfg.call_timeout_seconds))
            except claude_run.CliError as e:
                raise self._map(e) from e

    def _map(self, e: claude_run.CliError) -> LLMError:
        if e.kind == "limit":
            self._cool_until = time.time() + LIMIT_COOLDOWN_SECONDS
        if e.kind in ("missing", "auth", "limit"):
            hint = {"missing": " (install Claude Code, or use the bridge when running in a container)",
                    "auth": " (run `claude` once in a terminal and sign in)", "limit": ""}[e.kind]
            return LLMUnavailable(f"Claude CLI: {e}{hint}")
        return LLMError(f"Claude CLI: {e}")

    async def _via_bridge(self, system: str, prompt: str) -> str:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=None)
        try:
            r = await self._client.post(self.cfg.bridge_url.rstrip("/") + "/complete", headers={"Authorization": f"Bearer {self.token}"},
                                        json={"system": system, "prompt": prompt, "model": self.cfg.model})
        except httpx.HTTPError as e:
            raise claude_run.CliError("missing", f"the Claude bridge at {self.cfg.bridge_url} is not reachable ({type(e).__name__}); "
                                                 "start it on your computer: python scripts/claude_bridge.py") from e
        if r.status_code == 401:
            raise claude_run.CliError("auth", "the Claude bridge rejected the token (Settings, bridge token)")
        try:
            body = r.json()
        except ValueError:
            body = {}
        if r.status_code != 200 or "text" not in body:
            raise claude_run.CliError(str(body.get("kind") or "failed"), str(body.get("error") or f"bridge HTTP {r.status_code}")[:300])
        return str(body["text"])

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

