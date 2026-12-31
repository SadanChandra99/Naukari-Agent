"""Live event feed: log records emitted while a profile's run is active become per-profile events (SSE in the API).

The current profile travels in a ContextVar, so parallel runs (separate asyncio tasks) never mix their events up.
"""
from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import time
from collections import deque
from typing import Any, AsyncIterator

from app.logging_setup import RedactFilter

CURRENT_PROFILE: contextvars.ContextVar[str] = contextvars.ContextVar("current_profile", default="")
CURRENT_PLATFORM: contextvars.ContextVar[str] = contextvars.ContextVar("current_platform", default="")  # naukri | linkedin

_TYPES = {"apply result": "apply", "evaluated": "evaluated", "Q&A": "qa", "profile update finished": "update",
          "run failed": "error", "challenge solved manually": "challenge_solved", "agent step": "agent"}


class EventBus:
    def __init__(self, size: int = 3000) -> None:
        self._buf: deque[dict[str, Any]] = deque(maxlen=size)
        self._subs: set[asyncio.Queue] = set()
        self._next = 1
        self._loop: asyncio.AbstractEventLoop | None = None
        self.hooks: list = []  # sync callbacks(event); must not raise

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def publish(self, profile: str, type: str, message: str, data: dict[str, Any] | None = None, level: str = "INFO") -> dict[str, Any]:
        ev = {"id": self._next, "ts": time.time(), "profile": profile, "type": type, "level": level, "message": message[:500],
              "data": data or {}}
        self._next += 1
        self._buf.append(ev)
        for h in self.hooks:
            try:
                h(ev)
            except Exception:  # noqa: BLE001
                pass
        for q in list(self._subs):
            try:
                if self._loop and self._loop.is_running():
                    self._loop.call_soon_threadsafe(q.put_nowait, ev)
                else:
                    q.put_nowait(ev)
            except Exception:  # noqa: BLE001 - a slow/closed subscriber must never break a run
                self._subs.discard(q)
        return ev

    def history(self, profile: str | None = None, after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
        evs = [e for e in self._buf if e["id"] > after and (not profile or e["profile"] == profile)]
        return evs[-limit:]

    async def stream(self, profile: str | None = None, after: int = 0) -> AsyncIterator[dict[str, Any]]:
        q: asyncio.Queue = asyncio.Queue(maxsize=1000)
        self._subs.add(q)
        try:
            last = after
            for ev in self.history(profile, after, 500):  # catch up after a reconnect
                last = ev["id"]
                yield ev
            while True:
                ev = await q.get()
                if ev["id"] > last and (not profile or ev["profile"] == profile):
                    last = ev["id"]
                    yield ev
        finally:
            self._subs.discard(q)


class EventLogHandler(logging.Handler):
    """Turns app.* log records made inside a profile run into bus events (secrets redacted first)."""

    def __init__(self, bus: EventBus) -> None:
        super().__init__(level=logging.INFO)
        self.bus = bus
        self.addFilter(RedactFilter())

    def emit(self, record: logging.LogRecord) -> None:
        profile = CURRENT_PROFILE.get()
        if not profile or not record.name.startswith("app"):
            return
        msg = record.getMessage()
        ctx = getattr(record, "ctx", None) or {}
        typ = next((t for k, t in _TYPES.items() if msg.startswith(k)), "log")
        if msg.startswith("notify[challenge]"):
            typ = "challenge"
        try:
            json.dumps(ctx, default=str)
        except Exception:  # noqa: BLE001
            ctx = {}
        data = {k: v for k, v in ctx.items() if k not in ("profile", "platform")}
        if platform := CURRENT_PLATFORM.get():
            data["platform"] = platform
        self.bus.publish(profile, typ, msg, data, record.levelname)
