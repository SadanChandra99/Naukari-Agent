"""Make Ollama 'just work' on any machine (Windows / macOS / Linux): start the server and pull the model if needed.

Called once at startup. Never raises: if Ollama is not installed the agent still runs (rules only) and the log says
exactly what to do.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import time
from urllib.parse import urlparse

import httpx

log = logging.getLogger(__name__)


def _is_local(url: str) -> bool:
    return (urlparse(url).hostname or "") in ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def in_container() -> bool:
    return os.environ.get("CONTAINER") == "1" or os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")


def _default_gateway() -> str:
    """The container's default gateway = the host on a plain Linux Docker/Podman bridge (no host.docker.internal there)."""
    try:
        for line in open("/proc/net/route").read().splitlines()[1:]:
            f = line.split()
            if f[1] == "00000000":
                b = bytes.fromhex(f[2])[::-1]
                return ".".join(str(x) for x in b)
    except (OSError, ValueError, IndexError):
        pass
    return ""


def resolve_ollama_url(base_url: str) -> str:
    """Find the Ollama server wherever this program runs. Native: the configured URL. In a container 'localhost' is the container itself, so
    also try the host (Docker Desktop on Windows/macOS: host.docker.internal; Podman: host.containers.internal; Linux: the bridge gateway) and the
    compose service 'ollama'. Returns the first URL that answers, else the configured one (never raises)."""
    u = urlparse(base_url)
    port = u.port or 11434
    cands = [base_url]
    if in_container():
        hosts = ["host.docker.internal", "host.containers.internal", "ollama", "gateway.docker.internal", _default_gateway(), "172.17.0.1"]
        cands += [f"{u.scheme or 'http'}://{h}:{port}" for h in hosts if h and h != u.hostname]
    for c in cands:
        if _tags(c) is not None:
            if c != base_url:
                log.info("Ollama found at %s (configured %s)", c, base_url)
            return c
    if in_container():
        log.warning("Ollama was not reachable from the container. On Windows/macOS make Ollama listen on all interfaces (set the environment variable "
                    "OLLAMA_HOST=0.0.0.0, restart Ollama) or run the 'ollama' compose profile. Continuing with rule-based answers.")
    return base_url


def choose_model(base_url: str, wanted: str) -> str:
    """Use the configured model if installed; if not but the user has OTHER models, use one of those instead of downloading several GB."""
    models = _tags(base_url)
    if not models:
        return wanted
    base = wanted.split(":")[0]
    if any(m == wanted or (":" not in wanted and m.split(":")[0] == base) for m in models):
        return wanted
    chat = [m for m in models if not re.search(r"embed|vision|llava|clip", m, re.I)]
    if chat:
        log.info("Ollama model %s is not installed; using the installed %s", wanted, chat[0])
        return chat[0]
    return wanted


def _pull_via_api(base_url: str, model: str) -> bool:
    try:
        last = 0.0
        with httpx.stream("POST", f"{base_url.rstrip('/')}/api/pull", json={"name": model}, timeout=None) as r:
            for line in r.iter_lines():
                if time.monotonic() - last > 20 and line:
                    last = time.monotonic()
                    log.info("downloading %s ... %s", model, line[:90])
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("could not pull %s through the Ollama API: %s", model, e)
        return False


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
        if not exe or not _is_local(base_url):  # remote / container: the server downloads it for us
            log.info("model %s not found on the Ollama server; downloading it (one-time, a few GB) ...", model)
            return _pull_via_api(base_url, model)
        log.info("model %s not found; downloading it now (one-time, a few GB) ...", model)
        try:
            subprocess.run([exe, "pull", model], check=True, timeout=3600)  # noqa: S603
        except Exception as e:  # noqa: BLE001
            log.warning("could not pull %s: %s", model, e)
            return False
    return True
