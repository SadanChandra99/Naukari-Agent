"""Make Ollama 'just work' on any machine (Windows / macOS / Linux): start the server and pull the model if needed.

Called once at startup. Never raises: if Ollama is not installed the agent still runs (rules only) and the log says
exactly what to do.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import time
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)


def _is_local(url: str) -> bool:
    return (urlparse(url).hostname or "") in ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def _tags(base_url: str) -> list[str] | None:
    try:
        r = httpx.get(f"{base_url.rstrip('/')}/api/tags", timeout=3)
        r.raise_for_status()
        return [m.get("name", "") for m in r.json().get("models", [])]
    except Exception:  # noqa: BLE001 - any failure means "not reachable"
        return None


def ensure_ollama(base_url: str, model: str, wait_seconds: int = 25) -> bool:
    """True when the server is reachable AND the model is present."""
    models = _tags(base_url)
    exe = shutil.which("ollama")
    if models is None:
        if not exe:
            log.warning("Ollama is not installed. Get it from https://ollama.com/download (or run: python scripts/setup.py). "
                        "Continuing with rule-based answers only.")
            return False
        if not _is_local(base_url):
            log.warning("Ollama at %s is unreachable", base_url)
            return False
        log.info("starting 'ollama serve'")
        kw: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "stdin": subprocess.DEVNULL}
        if sys.platform == "win32":
            kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True
        try:
            subprocess.Popen([exe, "serve"], **kw)  # noqa: S603
        except OSError as e:
            log.warning("could not start ollama: %s", e)
            return False
        for _ in range(wait_seconds):
            time.sleep(1)
            if (models := _tags(base_url)) is not None:
                break
        if models is None:
            log.warning("ollama did not start within %ss", wait_seconds)
            return False

    base = model.split(":")[0]
    if not any(m == model or m.split(":")[0] == base and ":" not in model for m in models):
        if not exe:
            log.warning("Ollama model %s is missing; pull it with: ollama pull %s", model, model)
            return False
        log.info("model %s not found; downloading it now (one-time, a few GB) ...", model)
        try:
            subprocess.run([exe, "pull", model], check=True, timeout=3600)  # noqa: S603
        except Exception as e:  # noqa: BLE001
            log.warning("could not pull %s: %s", model, e)
            return False
    return True
