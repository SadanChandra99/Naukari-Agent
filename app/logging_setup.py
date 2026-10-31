"""Structured logging: console (readable) + rotating JSON-lines file, with secret redaction."""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from app.config import StorageCfg

_SECRET_NAME = re.compile(r"(PASSWORD|TOKEN|SECRET|API_KEY|_KEY$)", re.I)
_extra_secrets: set[str] = set()


def register_secret(value: str) -> None:
    if value and len(value) >= 4:
        _extra_secrets.add(value)


def _secrets() -> list[str]:
    vals = {v for k, v in os.environ.items() if _SECRET_NAME.search(k) and len(v) >= 4}
    return sorted(vals | _extra_secrets, key=len, reverse=True)


def redact(text: str) -> str:
    for s in _secrets():
        text = text.replace(s, "***")
    return text


class RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        ctx = getattr(record, "ctx", None)
        if ctx:
            record.ctx = json.loads(redact(json.dumps(ctx, default=str)))
        return True


class _Formatter(logging.Formatter):
    def __init__(self, as_json: bool) -> None:
        super().__init__()
        self.as_json = as_json

    def format(self, record: logging.LogRecord) -> str:
        ctx = getattr(record, "ctx", None) or {}
        msg = record.getMessage()
        if record.exc_info:
            msg += "\n" + self.formatException(record.exc_info)
        ts = datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="seconds")
        if self.as_json:
            return json.dumps({"ts": ts, "level": record.levelname, "logger": record.name, "msg": msg, **ctx},
                              default=str, ensure_ascii=False)
        extra = " ".join(f"{k}={v}" for k, v in ctx.items())
        return f"{ts} {record.levelname:<7} {record.name}: {msg}" + (f" | {extra}" if extra else "")


def setup_logging(cfg: StorageCfg) -> Path:
    log_dir = Path(cfg.log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "agent.log"
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(cfg.log_level.upper())
    console = logging.StreamHandler()
    console.setFormatter(_Formatter(as_json=False))
    fileh = RotatingFileHandler(log_file, maxBytes=cfg.log_max_mb * 1024 * 1024,
                                backupCount=cfg.log_backups, encoding="utf-8")
    fileh.setFormatter(_Formatter(as_json=True))
    for h in (console, fileh):
        h.addFilter(RedactFilter())
        root.addHandler(h)
    for noisy in ("httpx", "httpcore", "apscheduler", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return log_file


def tail_log(path: Path, n: int = 100) -> list[dict]:
    """Last N JSON log lines (used by the control API)."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            out.append({"msg": ln})
    return out
