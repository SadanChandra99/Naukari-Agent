#!/usr/bin/env python3
"""Lets the agent inside Docker/Podman use the Claude CLI that is installed and signed in on YOUR computer.

    python scripts/claude_bridge.py            (standard library only; needs the `claude` command on this computer)

It listens on localhost, accepts only requests that carry the secret token, and runs `claude -p` with every tool switched off
(a plain text completion: it can not read files, run commands or browse). Then, in the dashboard, open Settings, choose
"Claude (your Claude CLI)", and enter:   Bridge address  http://host.docker.internal:9324   and the token printed below.
The prompts contain CV and job text; they go to Anthropic through your own Claude account, like any hosted AI.
"""
from __future__ import annotations

import argparse
import asyncio
import hmac
import json
import os
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.ai import claude_run  # noqa: E402  (standard library only)

MAX_BODY = 2_000_000


def make_handler(token: str, command: str, default_model: str, gate: threading.Semaphore, timeout: float):
    class Handler(BaseHTTPRequestHandler):
        server_version = "claude-bridge"

        def log_message(self, fmt: str, *args) -> None:  # noqa: ANN002 - never log request bodies
            sys.stderr.write("bridge: " + (fmt % args) + "\n")

        def _send(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorised(self) -> bool:
            got = self.headers.get("Authorization", "")
            return hmac.compare_digest(got.encode(), f"Bearer {token}".encode())

        def do_GET(self) -> None:  # noqa: N802
            if not self._authorised():
                return self._send(401, {"error": "bad token"})
            if self.path == "/health":
                return self._send(200, {"ok": True, "claude": claude_run.find(command) or ""})
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorised():
                return self._send(401, {"error": "bad token"})
            if self.path != "/complete":
                return self._send(404, {"error": "not found"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if not 0 < n <= MAX_BODY:
                return self._send(413, {"error": "request too large or empty"})
            try:
                body = json.loads(self.rfile.read(n))
                system, prompt, model = str(body.get("system", "")), str(body["prompt"]), str(body.get("model") or default_model)
            except (ValueError, KeyError, TypeError):
                return self._send(400, {"error": "expected JSON with a 'prompt'"})
            with gate:
                try:
                    text = asyncio.run(claude_run.run(command, model, system, prompt, timeout=timeout))
                except claude_run.CliError as e:
                    return self._send(502, {"error": str(e), "kind": e.kind})
            self._send(200, {"text": text})

    return Handler


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=int(os.environ.get("CLAUDE_BRIDGE_PORT", "9324")))
    ap.add_argument("--host", default="")
    ap.add_argument("--token", default=os.environ.get("CLAUDE_BRIDGE_TOKEN", ""))
    ap.add_argument("--command", default="claude")
    ap.add_argument("--model", default="")
    ap.add_argument("--max-parallel", type=int, default=2)
    ap.add_argument("--timeout", type=float, default=120.0)
    a = ap.parse_args()
    if not claude_run.find(a.command):
        print(f"ERROR: '{a.command}' was not found. Install Claude Code and run `claude` once to sign in.", file=sys.stderr)
        return 2
    token = a.token or secrets.token_urlsafe(24)
    if len(token) < 16:
        print("ERROR: the token must be at least 16 characters", file=sys.stderr)
        return 2
    # Docker Desktop / Podman machines reach the host's localhost; plain Linux Docker reaches it through the bridge network.
    host = a.host or ("0.0.0.0" if sys.platform.startswith("linux") else "127.0.0.1")  # noqa: S104
    srv = ThreadingHTTPServer((host, a.port), make_handler(token, a.command, a.model, threading.Semaphore(max(1, a.max_parallel)), a.timeout))
    print(f"==> Claude bridge ready on {host}:{a.port}   (leave this window open)")
    print(f"    Settings > Claude: Bridge address  http://host.docker.internal:{a.port}")
    print(f"                       Bridge token    {token}", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nbridge stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
