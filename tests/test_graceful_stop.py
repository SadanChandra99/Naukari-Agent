"""A browser that cannot be reached must not pause the site for hours; Ctrl+C / `docker stop` stops runs and closes browsers first."""
from __future__ import annotations

import asyncio
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from app.agent import Agent
from app.config import load_settings
from app.errors import BrowserUnavailable
from app.notify import Notifier

ROOT = Path(__file__).resolve().parent.parent


class _Notifier(Notifier):
    def __init__(self) -> None:
        self.sent: list[tuple] = []

    async def notify(self, event: str, title: str, body: str = "") -> None:  # noqa: ANN001
        self.sent.append((event, title))


def test_browser_problems_never_open_the_circuit_breaker(repo, monkeypatch) -> None:
    s = load_settings(ROOT / "config" / "config.example.yaml", env={})
    s.context_file = str(ROOT / "CONTEXT.md")
    note = _Notifier()
    agent = Agent(s, repo=repo, notifier=note, llm=None)
    monkeypatch.setattr(type(s), "get_profile", lambda self, n: object())

    async def boom(kind, profile):  # noqa: ANN001
        raise BrowserUnavailable("cannot reach Chrome on your computer")
    monkeypatch.setattr(agent, "_run_once", boom)
    for _ in range(s.safety.breaker_failure_threshold + 3):  # far more failures than the threshold
        out = asyncio.run(agent.run("cycle", "Jane"))
        assert not out.ok and out.detail.startswith("browser:")
    assert not agent.breaker_for("Jane").is_open()
    assert note.sent and note.sent[0][0] == "error"


def test_sigterm_stops_runs_before_the_server_exits(tmp_path: Path) -> None:
    """Real process, real SIGTERM: graceful_stop must run (and finish) before the process exits."""
    marker = tmp_path / "events.txt"
    script = textwrap.dedent(f"""
        import asyncio, os, signal, sys, threading
        sys.path.insert(0, {str(ROOT)!r})
        from fastapi import FastAPI
        from app.web import make_server
        app = FastAPI()
        async def graceful_stop():
            open({str(marker)!r}, "a").write("stop-begin\\n")
            await asyncio.sleep(0.5)          # a run closing its browser
            open({str(marker)!r}, "a").write("stop-done\\n")
        app.state.graceful_stop = graceful_stop
        server = make_server(app, "127.0.0.1", 0)
        threading.Timer(1.5, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()
        server.run()
        open({str(marker)!r}, "a").write("exited\\n")
    """)
    r = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True, timeout=40)
    assert r.returncode == 0, r.stderr[-500:]
    assert marker.read_text().split() == ["stop-begin", "stop-done", "exited"]
