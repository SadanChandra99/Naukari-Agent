"""Persist the live event feed so the history survives a restart (the in-memory bus keeps only the last 3000 events).

Only meaningful events are stored: job outcomes are written by the repository itself (with their reason code), so `apply` log events are skipped
here; routine INFO log chatter is skipped too; warnings and errors always are kept. Everything passes through the log redactor again in
`Repository.log_activity`, and email bodies / codes are never part of an event in the first place.
"""
from __future__ import annotations

from typing import Any, Callable

from app.db.repository import Repository

KEEP_TYPES = {"evaluated", "qa", "update", "error", "challenge", "challenge_solved", "agent", "run", "browser", "auto", "activity"}


def persist_hook(repo: Repository) -> Callable[[dict[str, Any]], None]:
    def hook(ev: dict[str, Any]) -> None:
        typ, level = ev["type"], ev.get("level", "INFO")
        if typ not in KEEP_TYPES and not (typ == "log" and level in ("WARNING", "ERROR", "CRITICAL")):
            return
        data = ev.get("data") or {}
        repo.log_activity(ev["profile"], data.get("platform", ""), typ, ev.get("message", ""), level, data=data, ts=ev.get("ts"))
    return hook
