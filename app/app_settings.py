"""Machine-level settings the user edits on the Settings page (AI model, browser, time zone).

Stored in <data_dir>/app_settings.json; API keys in <data_dir>/app_secrets.json (chmod 600, never returned by the API, never logged).
Only the keys listed in FIELDS are accepted. Everything about a person (CV, preferences, logins) is per user, in config/profiles/<user>/.
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any

# dotted path -> (type, choices)
FIELDS: dict[str, tuple[type, tuple[str, ...] | None]] = {
    "llm.provider": (str, ("ollama", "groq", "gemini", "openai", "anthropic", "openai_compat", "claude_cli", "none")),
    "llm.fallback_chain": (list, None),
    "llm.ollama.base_url": (str, None),
    "llm.ollama.model": (str, None),
    "llm.groq.model": (str, None),
    "llm.gemini.model": (str, None),
    "llm.openai.model": (str, None),
    "llm.anthropic.model": (str, None),
    "llm.openai_compat.base_url": (str, None),
    "llm.openai_compat.model": (str, None),
    "llm.claude_cli.command": (str, None),
    "llm.claude_cli.model": (str, None),
    "llm.claude_cli.bridge_url": (str, None),
    "llm.claude_cli.daily_limit": (int, None),
    "llm.claude_cli.max_parallel": (int, None),
    "llm.claude_cli.agent_share": (int, None),
    "browser.headless": (bool, None),
    "schedule.timezone": (str, None),
}
PROVIDER_NAMES = ("ollama", "groq", "gemini", "openai", "anthropic", "openai_compat", "claude_cli")
INT_RANGES = {"llm.claude_cli.agent_share": (0, 100), "llm.claude_cli.max_parallel": (1, 8)}  # everything else: 0..100000
SECRET_NAMES = ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_COMPAT_API_KEY", "CLAUDE_BRIDGE_TOKEN")


def _paths(data_dir: str | os.PathLike[str]) -> tuple[Path, Path]:
    d = Path(data_dir)
    return d / "app_settings.json", d / "app_secrets.json"


def _read(p: Path) -> dict[str, Any]:
    try:
        v = json.loads(p.read_text(encoding="utf-8"))
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(p: Path, data: dict[str, Any], private: bool = False) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    if private:
        with contextlib.suppress(OSError):
            tmp.chmod(0o600)
    tmp.replace(p)


def flat(data_dir: str | os.PathLike[str]) -> dict[str, Any]:
    return {k: v for k, v in _read(_paths(data_dir)[0]).items() if k in FIELDS}


def load(data_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """The saved settings as a nested dict, ready to merge over the config."""
    out: dict[str, Any] = {}
    for dotted, v in flat(data_dir).items():
        node = out
        *parents, leaf = dotted.split(".")
        for k in parents:
            node = node.setdefault(k, {})
        node[leaf] = v
    return out


def validate(patch: dict[str, Any]) -> dict[str, Any]:
    clean: dict[str, Any] = {}
    for k, v in patch.items():
        if k not in FIELDS:
            raise ValueError(f"unknown setting: {k}")
        typ, choices = FIELDS[k]
        if typ is bool and not isinstance(v, bool):
            raise ValueError(f"{k} must be true or false")
        if typ is int:
            lo, hi = INT_RANGES.get(k, (0, 100_000))
            if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
                raise ValueError(f"{k} must be a whole number from {lo} to {hi}")
        if typ is list and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            raise ValueError(f"{k} must be a list of names")
        if k == "llm.fallback_chain" and (bad := [x for x in v if x not in PROVIDER_NAMES]):
            raise ValueError(f"llm.fallback_chain has unknown AI providers: {', '.join(bad)}")
        if typ is str:
            if not isinstance(v, str):
                raise ValueError(f"{k} must be text")
            v = v.strip()
            if choices and v not in choices:
                raise ValueError(f"{k} must be one of: {', '.join(choices)}")
        clean[k] = v
    return clean


def save(data_dir: str | os.PathLike[str], patch: dict[str, Any]) -> None:
    p = _paths(data_dir)[0]
    cur = _read(p)
    for k, v in validate(patch).items():
        if v in ("", None):
            cur.pop(k, None)  # empty = back to the default
        else:
            cur[k] = v
    _write(p, cur)


def secrets_set(data_dir: str | os.PathLike[str]) -> dict[str, bool]:
    saved = _read(_paths(data_dir)[1])
    return {n: bool(saved.get(n) or os.environ.get(n)) for n in SECRET_NAMES}


def save_secrets(data_dir: str | os.PathLike[str], values: dict[str, str]) -> None:
    p = _paths(data_dir)[1]
    cur = _read(p)
    for k, v in values.items():
        if k not in SECRET_NAMES:
            raise ValueError(f"unknown secret: {k}")
        if v.strip():
            cur[k] = v.strip()
        elif k in cur and v == "":
            continue  # empty box = keep what is saved
    _write(p, cur, private=True)


def clear_secret(data_dir: str | os.PathLike[str], name: str) -> None:
    p = _paths(data_dir)[1]
    cur = _read(p)
    cur.pop(name, None)
    _write(p, cur, private=True)
    os.environ.pop(name, None)


def export_secrets(data_dir: str | os.PathLike[str]) -> None:
    """Make the saved keys visible to the providers (they read the key from the environment variable named in the config)."""
    from app.logging_setup import register_secret

    for k, v in _read(_paths(data_dir)[1]).items():
        if k in SECRET_NAMES and isinstance(v, str) and v:
            os.environ[k] = v
            register_secret(v)
