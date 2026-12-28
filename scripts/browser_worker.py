#!/usr/bin/env python3
"""Chromium for a containerized backend: runs on YOUR computer, so the agent's browser window opens on your desktop (no VNC).

    start-container.* starts this for you.  Manually:  python scripts/browser_worker.py   (needs the `playwright` package)

It runs Playwright's browser server on localhost. The backend in the container connects to it (ws://host.docker.internal:PORT/<secret>)
and opens, drives and shows the real Chromium window here. The secret path comes from BROWSER_WORKER_TOKEN in the project's .env, so
nobody else on the network can drive your browser. Chromium is downloaded on first use. Everything you watch works as when running natively.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=int(os.environ.get("BROWSER_WORKER_PORT", "9323")))
    ap.add_argument("--host", default="")
    ap.add_argument("--token", default=os.environ.get("BROWSER_WORKER_TOKEN", ""))
    a = ap.parse_args()
    if not a.token or len(a.token) < 16:
        print("ERROR: a BROWSER_WORKER_TOKEN of 16+ characters is required (start-container creates it in .env)", file=sys.stderr)
        return 2
    # Docker Desktop / Podman machines reach the host's localhost; plain Linux Docker reaches it through the bridge, so listen on all
    # interfaces there. The secret path is the protection either way.
    host = a.host or ("0.0.0.0" if sys.platform.startswith("linux") else "127.0.0.1")  # noqa: S104
    print("==> Checking Chromium (first time downloads ~150 MB)", flush=True)
    if subprocess.call([sys.executable, "-m", "playwright", "install", "chromium"]) != 0:
        print("ERROR: could not install Chromium; check your internet connection", file=sys.stderr)
        return 1
    print(f"==> Browser server ready on {host}:{a.port}. The agent's Chromium windows will open on this computer.", flush=True)
    os.execv(sys.executable, [sys.executable, "-m", "playwright", "run-server", "--host", host, "--port", str(a.port), "--path", f"/{a.token}"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
