"""LLM provider that uses the user's own Claude CLI (no API key), with a DAILY CALL LIMIT so a busy run can not eat the whole subscription.

Two ways to reach the CLI:
* local:  the `claude` binary on the machine the agent runs on (running natively, not in a container);
* bridge: scripts/claude_bridge.py running on the host, for an agent inside Docker/Podman (the container has no `claude` or login).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from app.ai import claude_run
from app.ai.provider import LLM_PURPOSE, LLMProvider
from app.config import ClaudeCliCfg
from app.errors import LLMError, LLMUnavailable

try:
    import fcntl
except ImportError:  # Windows: the in-process lock is all there is
    fcntl = None  # type: ignore[assignment]

log = logging.getLogger(__name__)
LIMIT_COOLDOWN_SECONDS = 600  # after the CLI says "usage limit", stop calling it for 10 minutes
USAGE_FILE = "claude_cli_usage.json"


_LOCK = threading.RLock()  # one budget file is shared by every provider object in this process (reloaded settings build new ones)
WARN_AT = 0.8  # one notification when this share of the daily limit is used
_notice_hook: Callable[[str, str], None] | None = None


def set_notice_hook(fn: Callable[[str, str], None] | None) -> None:
    """Where the one-per-day '80% used' / 'limit reached' notices go besides the log (web.py wires the Notifier in)."""
    global _notice_hook
    _notice_hook = fn


def _notice(title: str, body: str) -> None:
    log.warning("%s", title)  # one line in the log / live activity
    if _notice_hook is not None:
        try:
            _notice_hook(title, body)
        except Exception:  # noqa: BLE001 - a notice must never break a call
            log.debug("notice hook failed", exc_info=True)


@contextlib.contextmanager
def _file_lock(path: Path | None):  # noqa: ANN202
    """Process-wide lock, plus an OS file lock where available so a second process on the same data folder counts correctly too."""
    with _LOCK:
        fh = None
        if path is not None and fcntl is not None:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                fh = open(path.with_suffix(".lock"), "w")  # noqa: SIM115, PTH123
                fcntl.flock(fh, fcntl.LOCK_EX)
            except OSError:
                fh = None
        try:
            yield
        finally:
            if fh is not None:
                with contextlib.suppress(OSError):
                    fcntl.flock(fh, fcntl.LOCK_UN)
                fh.close()


class DailyBudget:
    """Calls made today, kept in <data_dir>/claude_cli_usage.json so a restart does not reset the count. A new day (in the user's time zone)
    starts again at 0. limit 0 = unlimited. Counting is atomic (try_take), so parallel jobs and users can never go over the limit.
    The budget is per machine (one data folder), shared by every feature and every user on it."""

    def __init__(self, path: Path | None, tz: str = "UTC") -> None:
        self.path = path
        try:
            self.tz = ZoneInfo(tz or "UTC")
        except Exception:  # noqa: BLE001
            self.tz = ZoneInfo("UTC")
        self._mem: dict = {}

    def _today(self) -> str:
        return datetime.now(self.tz).strftime("%Y-%m-%d")

    def _load(self) -> dict:
        d: dict = {}
        if self.path is not None:
            try:
                d = json.loads(self.path.read_text())
            except (OSError, ValueError, TypeError):
                d = {}
        else:
            d = dict(self._mem)
        if not isinstance(d, dict) or d.get("day") != self._today():
            return {"day": self._today(), "calls": 0, "agent": 0, "flags": []}  # a new day starts at zero
        return {"day": d["day"], "calls": int(d.get("calls", 0) or 0), "agent": int(d.get("agent", 0) or 0),
                "flags": [str(x) for x in d.get("flags", []) if isinstance(x, str)]}

    def _save(self, d: dict) -> None:
        self._mem = dict(d)
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(d))
                tmp.replace(self.path)
            except OSError:
                log.warning("could not save the Claude CLI usage count")

    def used(self) -> int:
        return self._load()["calls"]

    def used_by_agent(self) -> int:
        return self._load()["agent"]

    def resets_at(self) -> str:
        """The next local midnight, ISO formatted (when today's count starts again)."""
        now = datetime.now(self.tz)
        return (now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)).isoformat(timespec="minutes")

    def take(self) -> int:
        """Count one call unconditionally; returns the number used today including this one."""
        with _file_lock(self.path):
            d = self._load()
            d["calls"] += 1
            self._save(d)
            return d["calls"]

    def try_take(self, limit: int, purpose: str = "", agent_cap: int | None = None) -> tuple[bool, str, int]:
        """Atomically count one call if it fits. Returns (ok, why_not, used_today). why_not is '' | 'limit' | 'agent'.
        purpose 'agent' is additionally capped at agent_cap, so the company-site agent can never use up what matching and screening need."""
        with _file_lock(self.path):
            d = self._load()
            if limit and d["calls"] >= limit:
                return False, "limit", d["calls"]
            if purpose == "agent" and agent_cap is not None and d["agent"] >= agent_cap:
                return False, "agent", d["calls"]
            d["calls"] += 1
            if purpose == "agent":
                d["agent"] += 1
            self._save(d)
            return True, "", d["calls"]

    def once_today(self, flag: str) -> bool:
        """True the first time it is asked today for this flag (used so a notice is sent once, not once per call)."""
        with _file_lock(self.path):
            d = self._load()
            if flag in d["flags"]:
                return False
            d["flags"].append(flag)
            self._save(d)
            return True


def usage_path(data_dir: str | os.PathLike[str] | None) -> Path | None:
    return Path(data_dir) / USAGE_FILE if data_dir else None


def agent_cap(limit: int, share: int) -> int | None:
    """How many of the day's calls the company-site agent may use (None = no separate cap)."""
    if not limit or share >= 100:
        return None
    return max(0, (limit * share) // 100)


def status(cfg: ClaudeCliCfg, data_dir: str | os.PathLike[str] | None, tz: str, env: dict[str, str] | None = None) -> dict:
    """What the Settings page and the setup check show: where the CLI is, and how much of today's allowance is used."""
    env = env if env is not None else dict(os.environ)
    exe = None if cfg.bridge_url else claude_run.find(cfg.command)
    mode = "bridge" if cfg.bridge_url else ("local" if exe else "missing")
    b = DailyBudget(usage_path(data_dir), tz)
    return {"mode": mode, "path": exe or "", "used_today": b.used(), "daily_limit": cfg.daily_limit, "agent_used_today": b.used_by_agent(),
            "agent_limit": agent_cap(cfg.daily_limit, cfg.agent_share), "resets_at": b.resets_at(), "bridge_token_set": bool(env.get(cfg.api_key_env))}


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
        if json_mode:
            system = (system + "\n\n" if system else "") + "Reply with a single JSON object only: no other text, no code fences."
        async with self._sem:
            self._reserve()  # counted just before the CLI / bridge is reached, atomically, so no combination of jobs can go over the limit
            try:
                if self.cfg.bridge_url:
                    return await self._via_bridge(system, prompt)
                return await claude_run.run(self.cfg.command, self.cfg.model, system, prompt, timeout=max(30.0, self.cfg.call_timeout_seconds))
            except claude_run.CliError as e:
                raise self._map(e) from e

    def _caps(self) -> tuple[int, int | None]:
        return self.cfg.daily_limit, agent_cap(self.cfg.daily_limit, self.cfg.agent_share)

    def _reserve(self) -> None:
        """Take one call from today's budget or raise LLMUnavailable (the fallback chain then moves on). Never reaches the CLI when refused."""
        limit, cap = self._caps()
        purpose = LLM_PURPOSE.get()
        ok, why, used = self.budget.try_take(limit, purpose, cap)
        if not ok:
            if why == "agent":
                if self.budget.once_today("agent_share"):
                    _notice(f"Claude share for the company-site AI agent ({cap} of {limit} calls) is used: the agent uses the next AI, or the "
                            "built-in rules, until tomorrow", "The rest of today's Claude calls are kept for job matching and screening answers. "
                            "Raise the daily limit or the agent share in Settings.")
                raise LLMUnavailable(f"Claude CLI: the AI agent's share of today's calls is used ({cap} of {limit}); the rest is kept for matching and screening")
            if self.budget.once_today("limit"):
                _notice(f"Claude daily limit of {limit} reached: using the next AI in your chain, or the built-in rules, until tomorrow",
                        "Raise the daily limit in Settings to continue today.")
            raise LLMUnavailable(f"Claude CLI daily limit reached ({limit} calls today); it continues tomorrow, or raise the limit in Settings")
        if limit and used >= int(limit * WARN_AT) and self.budget.once_today("warn80"):
            _notice(f"Claude calls today: {used} of {limit} ({round(100 * used / limit)}% used)",
                    "At the limit the agent switches to the next AI, or to rules. Raise the daily limit in Settings if you want more.")

    def usable(self, purpose: str = "") -> str:
        """'' when a call could go out now, else why not (so callers can run in rules mode with one clear message instead of failing)."""
        if time.time() < self._cool_until:
            return "Claude CLI is cooling down after hitting its usage limit"
        if not self.cfg.bridge_url and not claude_run.find(self.cfg.command):
            return "the Claude CLI was not found"
        limit, cap = self._caps()
        if limit and self.budget.used() >= limit:
            return f"Claude daily limit of {limit} calls reached"
        if purpose == "agent" and cap is not None and self.budget.used_by_agent() >= cap:
            return f"the AI agent's share of Claude calls ({cap} of {limit}) is used"
        return ""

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

