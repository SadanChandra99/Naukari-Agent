"""The Claude CLI provider: a fake `claude` executable stands in for the real one."""
from __future__ import annotations

import asyncio
import json
import os
import stat
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from app.ai import claude_run
from app.ai.claude_cli import ClaudeCliProvider, DailyBudget, usage_path
from app.ai.provider import FallbackProvider, LLMProvider, NullProvider, build_provider
from app.config import ClaudeCliCfg, LLMCfg
from app.errors import LLMError, LLMUnavailable

FAKE = f"""#!{sys.executable}
import json, os, sys
mode = os.environ.get("FAKE_MODE", "ok")
stdin = sys.stdin.read()
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "stdin": stdin, "cwd": os.getcwd(), "pid": os.getpid()}}) + "\\n")
if mode == "ok":
    print(json.dumps({{"type": "result", "is_error": False, "result": "OK:" + stdin[:20]}}))
elif mode == "json":
    print(json.dumps({{"type": "result", "is_error": False, "result": '{{"a": 1}}'}}))
elif mode == "auth":
    sys.stderr.write("Not logged in. Please run /login"); sys.exit(1)
elif mode == "limit":
    print(json.dumps({{"type": "result", "is_error": True, "result": "Claude usage limit reached"}})); sys.exit(1)
elif mode == "empty":
    print(json.dumps({{"type": "result", "is_error": False, "result": ""}}))
elif mode == "crash":
    sys.stderr.write("boom"); sys.exit(3)
elif mode == "sleep":
    import time; time.sleep(30)
"""


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    exe = tmp_path / "claude"
    exe.write_text(FAKE)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.setenv("FAKE_MODE", "ok")

    class F:
        path = str(exe)

        @staticmethod
        def calls() -> list[dict]:
            return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []

        @staticmethod
        def mode(m: str) -> None:
            monkeypatch.setenv("FAKE_MODE", m)

    return F


def provider(fake, tmp_path, **kw) -> ClaudeCliProvider:
    cfg = ClaudeCliCfg(command=fake.path, **kw)
    return ClaudeCliProvider(cfg, "", DailyBudget(usage_path(tmp_path), "UTC"))


def run(coro):
    return asyncio.run(coro)


def test_plain_completion_sends_the_prompt_on_stdin_with_every_tool_off(fake, tmp_path) -> None:
    p = provider(fake, tmp_path)
    assert run(p.complete("be terse", "hello there")).startswith("OK:hello there")
    c = fake.calls()[0]
    assert "hello there" not in " ".join(c["argv"])  # never on the command line (visible in `ps`)
    assert c["stdin"] == "hello there"
    a = c["argv"]
    assert "-p" in a and a[a.index("--tools") + 1] == "" and "--no-session-persistence" in a
    assert a[a.index("--system-prompt") + 1] == "be terse"
    assert Path(c["cwd"]).resolve() == Path(__import__("tempfile").gettempdir()).resolve()


def test_json_mode_asks_for_json_only(fake, tmp_path) -> None:
    fake.mode("json")
    p = provider(fake, tmp_path, model="sonnet")
    assert json.loads(run(p.complete("sys", "q", json_mode=True))) == {"a": 1}
    a = fake.calls()[0]["argv"]
    assert "single JSON object" in a[a.index("--system-prompt") + 1]
    assert a[a.index("--model") + 1] == "sonnet"


@pytest.mark.parametrize("mode,exc", [("auth", LLMUnavailable), ("limit", LLMUnavailable), ("empty", LLMError), ("crash", LLMError)])
def test_failures_are_mapped_to_readable_errors(fake, tmp_path, mode, exc) -> None:
    fake.mode(mode)
    with pytest.raises(exc) as e:
        run(provider(fake, tmp_path).complete("s", "p"))
    assert "Claude CLI" in str(e.value)
    if mode == "auth":
        assert "sign in" in str(e.value)


def test_a_usage_limit_stops_further_calls_for_a_while(fake, tmp_path) -> None:
    fake.mode("limit")
    p = provider(fake, tmp_path)
    with pytest.raises(LLMUnavailable):
        run(p.complete("s", "p"))
    n = len(fake.calls())
    with pytest.raises(LLMUnavailable, match="cooling down"):
        run(p.complete("s", "p"))
    assert len(fake.calls()) == n  # the CLI was not even started


def test_missing_binary_is_unavailable_and_skipped_by_build_provider(tmp_path) -> None:
    p = ClaudeCliProvider(ClaudeCliCfg(command=str(tmp_path / "nope")), "", DailyBudget(None))
    with pytest.raises(LLMUnavailable, match="not found"):
        run(p.complete("s", "p"))
    assert isinstance(build_provider(LLMCfg(provider="claude_cli", claude_cli=ClaudeCliCfg(command=str(tmp_path / "nope"))), {}), NullProvider)


def test_timeout_kills_the_child_process(fake, tmp_path) -> None:
    fake.mode("sleep")
    with pytest.raises(claude_run.CliError) as e:
        run(claude_run.run(fake.path, "", "s", "p", timeout=0.6))
    assert e.value.kind == "timeout"
    pid = fake.calls()[0]["pid"]
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        run(asyncio.sleep(0.1))
    else:
        pytest.fail("the claude process was left running")


def test_daily_limit_blocks_the_next_call_and_survives_a_restart(fake, tmp_path) -> None:
    p = provider(fake, tmp_path, daily_limit=2)
    run(p.complete("s", "1"))
    run(p.complete("s", "2"))
    with pytest.raises(LLMUnavailable, match="daily limit reached \\(2"):
        run(p.complete("s", "3"))
    assert len(fake.calls()) == 2
    again = provider(fake, tmp_path, daily_limit=2)  # a restart: the count comes from disk
    with pytest.raises(LLMUnavailable, match="daily limit"):
        run(again.complete("s", "4"))
    assert provider(fake, tmp_path, daily_limit=0).budget.used() == 2  # 0 = unlimited: still counted, never blocked
    run(provider(fake, tmp_path, daily_limit=0).complete("s", "5"))
    run(provider(fake, tmp_path, daily_limit=4).complete("s", "6"))  # 3 used so far: raising the limit applies at once


def test_the_count_starts_again_on_a_new_day(fake, tmp_path, monkeypatch) -> None:
    p = provider(fake, tmp_path, daily_limit=1)
    run(p.complete("s", "1"))
    with pytest.raises(LLMUnavailable):
        run(p.complete("s", "2"))
    monkeypatch.setattr(DailyBudget, "_today", lambda self: "2999-01-01")
    assert p.budget.used() == 0
    run(p.complete("s", "3"))


def test_simultaneous_calls_are_capped(monkeypatch, tmp_path) -> None:
    live = peak = 0

    async def slow(*a, **k):  # noqa: ANN002, ANN003
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0.15)
        live -= 1
        return "ok"

    monkeypatch.setattr(claude_run, "run", slow)
    p = ClaudeCliProvider(ClaudeCliCfg(max_parallel=2, daily_limit=0), "", DailyBudget(None))

    async def go() -> None:
        await asyncio.gather(*(p.complete("s", str(i)) for i in range(6)))

    run(go())
    assert peak == 2


def test_the_chain_moves_on_at_once_when_claude_is_out_of_calls(fake, tmp_path) -> None:
    class Next(LLMProvider):
        name = "next"

        async def complete(self, system, prompt, **k):  # noqa: ANN001, ANN003
            return "from-next"

    p = provider(fake, tmp_path, daily_limit=1)
    run(p.complete("s", "use up"))
    chain = FallbackProvider([p, Next()], timeout=5, retries=3)
    import time
    start = time.monotonic()
    assert run(chain.complete("s", "q")) == "from-next"
    assert len(fake.calls()) == 1  # and no retry delays were spent on the exhausted provider
    assert time.monotonic() - start < 2


def test_bridge_end_to_end_with_token(fake, tmp_path, monkeypatch) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
    import claude_bridge

    handler = claude_bridge.make_handler("t" * 20, fake.path, "", threading.Semaphore(2), 30.0)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        cfg = ClaudeCliCfg(command="does-not-matter", bridge_url=url, daily_limit=0)
        good = ClaudeCliProvider(cfg, "t" * 20, DailyBudget(None))
        assert run(good.complete("s", "via bridge")).startswith("OK:via bridge")
        bad = ClaudeCliProvider(cfg, "wrong-token-wrong-token", DailyBudget(None))
        with pytest.raises(LLMUnavailable, match="token"):
            run(bad.complete("s", "x"))
        fake.mode("auth")
        with pytest.raises(LLMUnavailable, match="sign in"):
            run(good.complete("s", "x"))
        assert len(fake.calls()) == 2  # the rejected-token request never reached the CLI
        assert build_provider(LLMCfg(provider="claude_cli", claude_cli=cfg), {"CLAUDE_BRIDGE_TOKEN": "t" * 20}).name.startswith("chain(claude_cli")
    finally:
        srv.shutdown()
        run(good.aclose())
