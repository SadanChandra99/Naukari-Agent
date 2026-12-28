#!/usr/bin/env python3
"""Run the web UI on THIS computer while the backend runs somewhere else (normally a Docker / Podman container). Standard library only.

    start-container.bat / ./start-container.sh   -> starts the backend container, then this UI, opens your browser signed in
    start-ui.bat        / ./start-ui.sh          -> only the UI, for a backend that is already running

How it works: this serves the pre-built UI (frontend/dist) on http://localhost:5742 and forwards /api/* to the backend (so there is no
CORS and the backend URL is not baked into anything). The access token is shared through the project's .env: the container is started
with that API_TOKEN, and this script reads the same file and opens the browser at  http://localhost:5742/#token=...  (a #fragment is
never sent over the network; the UI keeps it and clears the address bar). If the backend was started some other way, the token is looked up
in data/api_token or asked from the running container. Nothing is hard-coded and no build ever contains a token.
"""
from __future__ import annotations

import argparse
import http.client
import http.server
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "frontend" / "dist"
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers", "transfer-encoding", "upgrade", "host"}


def say(msg: str) -> None:
    print(f"==> {msg}", flush=True)


def die(msg: str, fix: str = "") -> None:
    print(f"\nERROR: {msg}" + (f"\n    Fix: {fix}" if fix else ""), flush=True)
    sys.exit(1)


# ------------------------------------------------------------------ the web server: static UI + /api proxy
def make_handler(backend: str, dist: Path):  # noqa: ANN201
    u = urllib.parse.urlsplit(backend)
    host, port = u.hostname or "127.0.0.1", u.port or (443 if u.scheme == "https" else 80)

    class Handler(http.server.SimpleHTTPRequestHandler):
        protocol_version = "HTTP/1.0"  # one request per connection: lets us stream (SSE) without chunk bookkeeping

        def __init__(self, *a, **k) -> None:  # noqa: ANN002, ANN003
            super().__init__(*a, directory=str(dist), **k)

        def log_message(self, *args) -> None:  # noqa: ANN002
            pass

        def end_headers(self) -> None:
            if not self.path.startswith("/api/"):
                self.send_header("Cache-Control", "no-cache")  # a rebuilt UI is picked up immediately
            super().end_headers()

        def _proxy(self) -> None:
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else None
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
            headers["Host"] = f"{host}:{port}"
            try:
                conn = (http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection)(host, port, timeout=3600)
                conn.request(self.command, self.path, body, headers)
                r = conn.getresponse()
            except OSError:
                data = json.dumps({"detail": f"The backend is not reachable at {backend}. Start it (start-container) and reload."}).encode()
                self.send_response(502)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() not in HOP:
                    self.send_header(k, v)
            self.end_headers()
            try:
                while chunk := r.read1(8192):
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass  # the browser closed the page (or the event stream)
            finally:
                conn.close()

        def do_GET(self) -> None:  # noqa: N802
            if self.path.startswith("/api/"):
                return self._proxy()
            rel = urllib.parse.urlsplit(self.path).path.lstrip("/")
            if rel and not (dist / rel).is_file() and "." not in rel.rsplit("/", 1)[-1]:
                self.path = "/index.html"  # single-page app: every unknown route is the app
            return super().do_GET()

        def do_HEAD(self) -> None:  # noqa: N802
            return self._proxy() if self.path.startswith("/api/") else super().do_HEAD()

        do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = lambda self: self._proxy()  # noqa: E731

    return Handler


def make_server(backend: str, host: str, port: int, dist: Path = DIST) -> http.server.ThreadingHTTPServer:
    srv = http.server.ThreadingHTTPServer((host, port), make_handler(backend, dist))
    srv.daemon_threads = True
    return srv


# ------------------------------------------------------------------ the shared access token
def read_env(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$", line)
            if m and not line.lstrip().startswith("#"):
                out[m.group(1)] = m.group(2).strip("'\"")
    return out


def ensure_token(name: str = "API_TOKEN") -> str:
    """A random secret named `name` in the project's .env (created once, kept). The container is started with it, so both sides agree."""
    env = ROOT / ".env"
    if not env.exists():
        example = ROOT / ".env.example"
        env.write_text(example.read_text(encoding="utf-8") if example.exists() else "", encoding="utf-8")
    tok = read_env(env).get(name, "")
    if not tok:
        lines = [ln for ln in env.read_text(encoding="utf-8").splitlines() if not ln.startswith(f"{name}=")]
        tok = secrets.token_urlsafe(24)
        env.write_text("\n".join(lines).rstrip("\n") + f"\n{name}={tok}\n", encoding="utf-8")
        try:
            env.chmod(0o600)
        except OSError:
            pass
    return tok


# ------------------------------------------------------------------ the backend container
def compose_cmd() -> list[str]:
    for rt in ("docker", "podman"):
        exe = shutil.which(rt)
        if exe and subprocess.run([exe, "compose", "version"], capture_output=True).returncode == 0:
            return [exe, "compose"]
    for name in ("docker-compose", "podman-compose"):
        if shutil.which(name):
            return [name]
    die("Docker (or Podman) was not found.", "install Docker Desktop from https://www.docker.com/products/docker-desktop/ (or Podman), start it, and run this again. "
        "Without containers use start.bat / ./start.sh instead.")
    return []


def backend_up(backend: str, timeout: float = 2.0) -> bool:
    u = urllib.parse.urlsplit(backend)
    try:
        with socket.create_connection((u.hostname or "127.0.0.1", u.port or 80), timeout=timeout):
            pass
        c = http.client.HTTPConnection(u.hostname or "127.0.0.1", u.port or 80, timeout=timeout)
        c.request("GET", "/api/v1/health")
        return c.getresponse().status == 200
    except OSError:
        return False


def playwright_version() -> str:
    """The container installs requirements.txt, so the browser server on this computer must run the very same Playwright version."""
    m = re.search(r"^playwright==([\w.]+)", (ROOT / "requirements.txt").read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else ""


def port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def stop_tree(proc: subprocess.Popen) -> None:
    """Stop the browser server and everything it started (uv -> python -> node -> chromium)."""
    if proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        else:
            import signal

            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
    except (OSError, ProcessLookupError):
        proc.terminate()


def start_browser_worker(port: int) -> tuple[subprocess.Popen | None, str]:
    """Playwright's browser server on THIS computer: the agent in the container opens its Chromium windows here (no VNC)."""
    uv = os.environ.get("NAUKRI_UV") or shutil.which("uv")
    if not uv:
        die("cannot find the Python tool (uv) needed for the browser on your computer.", "run start-container.* (they provide it) or use --container-browser")
    secret = ensure_token("BROWSER_WORKER_TOKEN")
    if port_open("127.0.0.1", port):  # a browser server from an earlier run (same secret, kept in .env)
        say(f"Browser server already running on port {port}; reusing it")
        return None, secret
    say("Starting the browser on this computer (first time: downloads Chromium, ~150 MB)")
    proc = subprocess.Popen([uv, "run", "--no-project", "--python", "3.12", "--with", f"playwright=={playwright_version()}", str(ROOT / "scripts" / "browser_worker.py"),
                             "--port", str(port)], cwd=ROOT, env={**os.environ, "BROWSER_WORKER_TOKEN": secret, "PYTHONUTF8": "1"},
                            start_new_session=(os.name != "nt"))
    for _ in range(600):
        if port_open("127.0.0.1", port):
            return proc, secret
        if proc.poll() is not None:
            die("the browser server could not start.", "see the messages above (internet needed once to download Chromium)")
        time.sleep(0.5)
    stop_tree(proc)
    die("the browser server did not start in 5 minutes.")
    return proc, secret


def start_container(token: str, backend: str, remote_browser: str = "") -> None:
    cc = compose_cmd()
    env = {**os.environ, "API_TOKEN": token, "BROWSER_REMOTE_URL": remote_browser}
    say("Starting the backend container (first time: downloads or builds the image, a few minutes)")
    if subprocess.call([*cc, "up", "-d"], cwd=ROOT, env=env) != 0:
        say("Pulling failed; building the image from this folder instead")
        if subprocess.call([*cc, "up", "-d", "--build"], cwd=ROOT, env=env) != 0:
            die("the container could not be started.", "make sure Docker Desktop / Podman is running (whale icon), then run again")
    say("Waiting for the backend")
    for _ in range(120):
        if backend_up(backend):
            return
        time.sleep(1)
    die(f"the backend did not answer at {backend} within 2 minutes.", f"look at the logs:  {' '.join(cc)} logs agent")


def find_token(explicit: str) -> str:
    if explicit:
        return explicit
    if os.environ.get("API_TOKEN"):
        return os.environ["API_TOKEN"]
    if (t := read_env(ROOT / ".env").get("API_TOKEN")):
        return t
    f = ROOT / "data" / "api_token"
    if f.is_file() and f.read_text().strip():
        return f.read_text().strip()
    try:  # a container started some other way keeps its generated token in /data/api_token
        out = subprocess.run([*compose_cmd(), "exec", "-T", "agent", "cat", "/data/api_token"], cwd=ROOT, capture_output=True, text=True, timeout=30)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError, SystemExit):
        return ""


def free_port(start: int, host: str) -> int:
    for p in range(start, start + 50):
        with socket.socket() as s:
            if s.connect_ex((host, p)) != 0:
                return p
    return start


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--container", action="store_true", help="start the backend container first (Docker or Podman)")
    ap.add_argument("--backend", default=os.environ.get("NAUKRI_BACKEND", "http://127.0.0.1:8742"))
    ap.add_argument("--token", default="", help="access token (default: read from .env)")
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--container-browser", action="store_true", help="keep the agent's Chromium inside the container (watch it over VNC at :6080) instead of on this computer")
    ap.add_argument("--browser-port", type=int, default=9323)
    ap.add_argument("--image", default="", help="container image to run, e.g. ghcr.io/sadanchandra99/naukari-agent:feature-x (a branch build); default: latest")
    a = ap.parse_args()
    os.chdir(ROOT)

    sys.path.insert(0, str(ROOT / "scripts"))
    import build_ui

    state = build_ui.ensure(say)
    if state == "missing":
        die("the web UI is missing.", "re-download the project (frontend/dist is part of it)")

    if a.image:
        os.environ["AGENT_IMAGE"] = a.image  # docker-compose.yml: image: ${AGENT_IMAGE:-...:latest}
    token = ensure_token() if a.container else find_token(a.token)
    worker: subprocess.Popen | None = None
    if a.container:
        remote = ""
        if not a.container_browser:
            worker, secret = start_browser_worker(a.browser_port)
            remote = f"ws://host.docker.internal:{a.browser_port}/{secret}"
        start_container(token, a.backend, remote)
    elif not backend_up(a.backend):
        print(f"    note: no backend answers at {a.backend} yet. Start it (start-container) or pass --backend URL; the UI shows an error until then.")
    if not token:
        print("    note: could not find the access token; the UI will ask for it once (docker compose exec agent cat /data/api_token).")

    port = a.port or free_port(5742, a.host)
    srv = make_server(a.backend, a.host, port)
    url = f"http://localhost:{port}"
    say(f"Web UI on this computer: {url}   ->   backend {a.backend}")
    if not a.no_browser:
        threading.Timer(1.0, lambda: webbrowser.open(f"{url}/#token={token}" if token else url)).start()
    print("    Press Ctrl+C to stop the UI and the browser (the backend container keeps running; stop it with: docker compose down)", flush=True)
    import signal

    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))  # `kill` / closing the window must also stop the browser server
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if worker:
            stop_tree(worker)
    return 0


if __name__ == "__main__":
    sys.exit(main())
