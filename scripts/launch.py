#!/usr/bin/env python3
"""Start Naukri Agent on Windows, macOS or Linux with ONE command (standard library only):

    start.bat (Windows, double-click)   ./start.sh (macOS/Linux)   -> they fetch a private Python 3.12, then run this file.
    python scripts/launch.py            (if you already have Python 3.11-3.13)

First run: creates .venv (if needed), installs the Python packages and Chromium, creates .env (no config file is needed).
The web UI ships pre-built (frontend/dist), so Node.js is NOT needed; it is only used if you pass --rebuild-ui.
Every run: starts the backend, which serves the web UI on the same port, and opens it in your browser.
Options:  --port N   --host H   --no-browser   --rebuild-ui
No Python / Node on this machine?  Use Docker instead:  docker compose up -d   (see docs/DOCKER.md)
"""
from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIN = sys.platform == "win32"
VENV = ROOT / ".venv"
VPY = VENV / ("Scripts/python.exe" if WIN else "bin/python")


def say(msg: str) -> None:
    print(f"==> {msg}", flush=True)


def die(msg: str, fix: str = "") -> None:
    print(f"\nERROR: {msg}" + (f"\n    Fix: {fix}" if fix else ""), flush=True)
    sys.exit(1)


def run(cmd: list[str], cwd: Path = ROOT, **kw) -> int:
    return subprocess.call(cmd, cwd=cwd, **kw)


def find_python() -> str:
    if (3, 11) <= sys.version_info[:2] < (3, 14):
        return sys.executable
    for cand in (["py", "-3.12"], ["py", "-3.13"], ["py", "-3.11"], ["python3.12"], ["python3.13"], ["python3.11"]):
        if shutil.which(cand[0]):
            try:
                out = subprocess.run([*cand, "-c", "import sys;print(sys.version_info[:2]>=(3,11) and sys.version_info[:2]<(3,14))"],
                                     capture_output=True, text=True, timeout=20).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                continue
            if out == "True":
                return " ".join(cand)
    die(f"Python {sys.version.split()[0]} found; need 3.11, 3.12 or 3.13.", "run start.bat (Windows) or ./start.sh (macOS/Linux): they download the right Python by themselves, "
        "or use Docker: docker compose up -d")
    return ""


def free_port(start: int) -> int:
    for p in range(start, start + 50):
        with socket.socket() as s:
            s.settimeout(0.3)
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    return start


def ensure_venv() -> None:
    if not VPY.exists():
        say("Creating the virtual environment (.venv)")
        py = find_python().split()
        if run([*py, "-m", "venv", str(VENV)]) != 0 or not VPY.exists():
            die("could not create .venv", "Linux: sudo apt install python3-venv")
    req = ROOT / "requirements.txt"
    digest = hashlib.sha1(req.read_bytes()).hexdigest()
    stamp = VENV / ".req-hash"
    if not stamp.exists() or stamp.read_text().strip() != digest:
        say("Installing Python packages (first run takes a minute)")
        run([str(VPY), "-m", "pip", "install", "-q", "--upgrade", "pip"])
        if run([str(VPY), "-m", "pip", "install", "-q", "-r", str(req)]) != 0:
            die("pip install failed", "check your internet connection and run again")
        stamp.write_text(digest)
    else:
        print("    packages up to date")


def ensure_chromium() -> None:
    probe = "import os,sys;from playwright.sync_api import sync_playwright as s\nwith s() as p: sys.exit(0 if os.path.exists(p.chromium.executable_path) else 1)"
    if run([str(VPY), "-c", probe], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) != 0:
        say("Installing Chromium (one time, ~150 MB)")
        if run([str(VPY), "-m", "playwright", "install", "chromium"]) != 0:
            die("Chromium install failed", f"run: {VPY} -m playwright install chromium")
    else:
        print("    Chromium present")


def ensure_ui(rebuild: bool) -> None:
    dist = ROOT / "frontend" / "dist" / "index.html"
    if dist.exists() and not rebuild:
        print("    web UI already built")
        return
    npm = shutil.which("npm.cmd" if WIN else "npm") or shutil.which("npm")
    if not npm:
        die("the web UI is not built and Node.js is not installed.", "re-download the project (frontend/dist is part of it), or install Node.js 18+ and run again, or use Docker: docker compose up -d")
    say("Building the web UI (one time, ~1-2 minutes)")
    fe = ROOT / "frontend"
    if run([npm, "ci", "--no-audit", "--no-fund"], cwd=fe) != 0 and run([npm, "install", "--no-audit", "--no-fund"], cwd=fe) != 0:
        die("npm install failed", "check your internet connection and run again")
    if run([npm, "run", "build"], cwd=fe) != 0:
        die("the UI build failed")


def ensure_config() -> None:
    env = ROOT / ".env"
    if not env.exists():
        shutil.copy(ROOT / ".env.example", env)
        print("    created .env")
    text = env.read_text(encoding="utf-8")
    if not any(line.startswith("API_TOKEN=") and line.split("=", 1)[1].strip() for line in text.splitlines()):  # missing or empty
        text = "\n".join(line for line in text.splitlines() if not line.startswith("API_TOKEN="))
        env.write_text(text.rstrip("\n") + f"\nAPI_TOKEN={secrets.token_urlsafe(24)}\n", encoding="utf-8")
    for d in ("config/profiles", "config/resumes/inbox", "data"):
        (ROOT / d).mkdir(parents=True, exist_ok=True)


def token() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("API_TOKEN="):
            return line.split("=", 1)[1].strip()
    return ""


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=0)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument("--rebuild-ui", action="store_true")
    a = ap.parse_args()
    os.chdir(ROOT)
    say("Checking Python")
    find_python()
    ensure_venv()
    say("Checking the Chromium browser")
    ensure_chromium()
    say("Checking the web UI")
    ensure_ui(a.rebuild_ui)
    say("Checking config files")
    ensure_config()
    port = a.port or free_port(8742)
    url = f"http://{'localhost' if a.host in ('127.0.0.1', '0.0.0.0') else a.host}:{port}"
    from_ollama = shutil.which("ollama")
    print("    Ollama (local AI): " + ("found" if from_ollama else "not installed - answers use your profile rules (https://ollama.com/download to add it)"))
    say(f"Starting Naukri Agent -> {url}   (access token: {token()})")
    env = {**os.environ, "WEB_HOST": a.host, "WEB_PORT": str(port), "PYTHONUTF8": "1"}
    (ROOT / ".backend-port").write_text(str(port))
    if not a.no_browser:
        threading.Timer(4.0, lambda: webbrowser.open(f"{url}/#token={token()}")).start()  # the UI keeps the token and clears the address bar
    try:
        return subprocess.call([str(VPY), "-m", "app.web"], cwd=ROOT, env=env)
    except KeyboardInterrupt:
        time.sleep(0.2)
        return 0


if __name__ == "__main__":
    sys.exit(main())
