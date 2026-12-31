"""One lookup for the user's own settings files, in ONE documented order (first hit wins):

    1. real environment variables              (a deployment / CI override)
    2. <user folder>/.env                      (config/profiles/<name>/.env, chmod 600: this person's own values)
    3. share/.env                              (the file an end user fills in from share/.env.example; the launcher mounts it at /app/share/.env)
    4. the default                             (empty, or what the caller passes)

A per-user file beats the shared one, so several people on one machine never share an account email or password by accident.
Nothing here is ever sent to an AI: callers pass these values to the browser only, through placeholders.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path

from dotenv import dotenv_values

from app.logging_setup import register_secret

ROOT = Path(__file__).resolve().parent.parent
SECRET_HINTS = ("PASSWORD", "API_KEY", "TOKEN", "SECRET")
# what share/.env may set for the whole machine (the AI options); everything else in it is read per user, on demand
SHARED_AI_KEYS = ("LLM_PROVIDER", "CLAUDE_DAILY_LIMIT", "OPENAI_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY")


def shared_env_file(env: Mapping[str, str] | None = None) -> Path | None:
    env = os.environ if env is None else env
    p = Path(env["SHARED_ENV_FILE"]) if env.get("SHARED_ENV_FILE") else ROOT / "share" / ".env"
    return p if p.is_file() else None


def read_file(path: Path | None) -> dict[str, str]:
    if path is None or not path.is_file():
        return {}
    try:
        return {k: v for k, v in dotenv_values(path).items() if v not in (None, "")}
    except (OSError, ValueError):
        return {}


def host_token(host: str) -> str:
    """'careers.acme.co.in' -> 'CAREERS_ACME_CO_IN' (the middle of SITE_<HOST>_EMAIL)."""
    return re.sub(r"[^A-Z0-9]+", "_", host.upper()).strip("_")


def host_candidates(host: str) -> list[str]:
    """The exact host first, then its registrable domain (so SITE_ACME_CO_IN_EMAIL covers jobs.acme.co.in too)."""
    from app.agent_apply.guards import registrable
    host = host.lower().removeprefix("www.")
    out = [host_token(host)]
    if (r := host_token(registrable(host))) and r not in out:
        out.append(r)
    return [t for t in out if t]


class UserEnv:
    """Reads the layers on every call (the files are tiny), so an edit in the UI or in a file applies to the next job without a restart."""

    def __init__(self, folder: str | Path | None = None, shared: Path | None = None, env: Mapping[str, str] | None = None) -> None:
        self.folder = Path(folder) if folder else None
        self._env = env
        self._shared = shared

    def _layers(self) -> list[Mapping[str, str]]:
        real = os.environ if self._env is None else self._env
        mine = read_file(self.folder / ".env") if self.folder else {}
        shared = read_file(self._shared if self._shared is not None else shared_env_file(real))
        return [{k: v for k, v in real.items() if v != ""}, mine, shared]

    def get(self, name: str, default: str = "") -> str:
        for layer in self._layers():
            if v := str(layer.get(name, "")).strip():
                if any(h in name.upper() for h in SECRET_HINTS):
                    register_secret(v)  # so it is redacted from every log line
                return v
        return default

    def site(self, host: str, field: str) -> str:
        """SITE_<HOST>_<FIELD> for this host (EMAIL, PASSWORD, USERNAME), exact host before the registrable domain."""
        for tok in host_candidates(host):
            if v := self.get(f"SITE_{tok}_{field.upper()}"):
                return v
        return ""

    def source(self, name: str) -> str:
        """Which layer a value comes from: 'environment' | 'user file' | 'shared file' | '' (for the Settings / Edit-user help text)."""
        for label, layer in zip(("environment", "user file", "shared file"), self._layers(), strict=True):
            if str(layer.get(name, "")).strip():
                return label
        return ""


def load_shared_into_environ(env: dict[str, str] | None = None) -> list[str]:
    """Fill the machine-wide AI options from share/.env into the process environment WITHOUT overriding anything already set
    (real env wins; what the user saves in Settings is applied afterwards and wins over both). Returns the names it set."""
    target = os.environ if env is None else env
    set_names: list[str] = []
    for k, v in read_file(shared_env_file(target)).items():
        if k in SHARED_AI_KEYS and not target.get(k):
            target[k] = v
            set_names.append(k)
            if any(h in k for h in SECRET_HINTS):
                register_secret(v)
    return set_names
