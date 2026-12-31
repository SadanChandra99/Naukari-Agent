"""The Claude daily budget (250 by default), the agent's share of it, the new OpenAI / Anthropic providers, and the rules fallback."""
from __future__ import annotations

import asyncio
import threading
from pathlib import Path

import httpx
import pytest

from app.ai import claude_cli, claude_run
from app.ai.claude_cli import ClaudeCliProvider, DailyBudget, agent_cap, usage_path
from app.ai.provider import LLMProvider, NullProvider, build_provider, purpose
from app.config import ClaudeCliCfg, LLMCfg
from app.errors import LLMUnavailable


def run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def cli(monkeypatch):
    """A Claude CLI that never starts a process: it just counts the calls that reach it."""
    calls: list[str] = []

    async def fake(command, model, system, prompt, timeout=0):  # noqa: ANN001
        calls.append(prompt)
        return "ok"

    monkeypatch.setattr(claude_run, "run", fake)
    monkeypatch.setattr(claude_run, "find", lambda c: "/fake/claude")
    monkeypatch.setattr(claude_cli, "_notice_hook", None)
    return calls


def prov(tmp_path: Path, **kw) -> ClaudeCliProvider:
    return ClaudeCliProvider(ClaudeCliCfg(**kw), "", DailyBudget(usage_path(tmp_path), "UTC"))


def test_the_default_daily_budget_is_250_and_unlimited_is_zero() -> None:
    assert ClaudeCliCfg().daily_limit == 250 and ClaudeCliCfg().agent_share == 60
    assert agent_cap(250, 60) == 150 and agent_cap(0, 60) is None and agent_cap(250, 100) is None


def test_the_251st_call_is_refused_locally_without_reaching_the_cli(cli, tmp_path) -> None:
    p = prov(tmp_path)
    for i in range(250):
        run(p.complete("s", str(i)))
    assert len(cli) == 250
    with pytest.raises(LLMUnavailable, match="daily limit reached \\(250"):
        run(p.complete("s", "251"))
    assert len(cli) == 250  # the refused call never reached the CLI
    assert p.budget.used() == 250


def test_the_count_survives_a_new_budget_object_and_resets_on_a_new_day(cli, tmp_path, monkeypatch) -> None:
    run(prov(tmp_path, daily_limit=5).complete("s", "a"))
    run(prov(tmp_path, daily_limit=5).complete("s", "b"))
    assert DailyBudget(usage_path(tmp_path), "UTC").used() == 2
    monkeypatch.setattr(DailyBudget, "_today", lambda self: "2999-01-01")
    assert DailyBudget(usage_path(tmp_path), "UTC").used() == 0


def test_the_day_follows_the_users_time_zone(tmp_path, monkeypatch) -> None:
    from datetime import datetime, timezone
    import app.ai.claude_cli as mod

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ANN001, ANN206
            return datetime(2030, 6, 1, 20, 0, tzinfo=timezone.utc).astimezone(tz)  # 20:00 UTC = next day 01:30 in Kolkata

    monkeypatch.setattr(mod, "datetime", Fixed)
    assert DailyBudget(None, "UTC")._today() == "2030-06-01"
    assert DailyBudget(None, "Asia/Kolkata")._today() == "2030-06-02"
    assert DailyBudget(None, "Asia/Kolkata").resets_at().startswith("2030-06-03T00:00")


def test_concurrent_calls_never_exceed_the_limit(tmp_path) -> None:
    b = DailyBudget(usage_path(tmp_path), "UTC")
    granted = []

    def worker() -> None:
        for _ in range(20):
            if b.try_take(50)[0]:
                granted.append(1)

    ts = [threading.Thread(target=worker) for _ in range(8)]  # 160 attempts for 50 calls, from 8 threads
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(granted) == 50 and b.used() == 50


def test_limit_zero_means_unlimited(cli, tmp_path) -> None:
    p = prov(tmp_path, daily_limit=0)
    for i in range(30):
        run(p.complete("s", str(i)))
    assert len(cli) == 30


def test_the_agent_cannot_use_the_share_kept_for_screening(cli, tmp_path) -> None:
    p = prov(tmp_path, daily_limit=10, agent_share=50)  # the agent may use 5 of 10
    with purpose("agent"):
        for i in range(5):
            run(p.complete("s", f"agent{i}"))
        with pytest.raises(LLMUnavailable, match="AI agent's share"):
            run(p.complete("s", "agent-6"))
    for i in range(5):  # screening / matching can still use all the rest
        run(p.complete("s", f"screen{i}"))
    with pytest.raises(LLMUnavailable, match="daily limit"):
        run(p.complete("s", "screen-6"))
    assert len(cli) == 10 and p.budget.used_by_agent() == 5


def test_usable_says_why_when_a_call_would_not_go_out(cli, tmp_path) -> None:
    p = prov(tmp_path, daily_limit=2, agent_share=50)
    assert p.usable("agent") == "" and p.usable() == ""
    with purpose("agent"):
        run(p.complete("s", "1"))
    assert "share" in p.usable("agent") and p.usable() == ""  # the agent is out, screening still has a call
    run(p.complete("s", "2"))
    assert "daily limit of 2" in p.usable()


def test_one_log_line_when_the_limit_is_reached_and_one_notice_at_80_percent(cli, tmp_path, caplog) -> None:
    got: list[str] = []
    claude_cli.set_notice_hook(lambda title, body: got.append(title))
    try:
        p = prov(tmp_path, daily_limit=10)
        with caplog.at_level("WARNING"):
            for i in range(10):
                run(p.complete("s", str(i)))
            for _ in range(5):
                with pytest.raises(LLMUnavailable):
                    run(p.complete("s", "x"))
        assert sum("daily limit of 10 reached" in r.getMessage() for r in caplog.records) == 1
        assert [t for t in got if "80%" in t or "8 of 10" in t] == ["Claude calls today: 8 of 10 (80% used)"]
        assert sum("limit of 10 reached" in t for t in got) == 1
    finally:
        claude_cli.set_notice_hook(None)


def test_an_exhausted_claude_falls_to_the_next_ai_in_the_chain(cli, tmp_path) -> None:
    class Next(LLMProvider):
        name = "next"

        async def complete(self, system, prompt, **k):  # noqa: ANN001, ANN003
            return "from-next"

    from app.ai.provider import FallbackProvider
    p = prov(tmp_path, daily_limit=1)
    chain = FallbackProvider([p, Next()], timeout=5, retries=2)
    assert run(chain.complete("s", "1")) == "ok"
    assert run(chain.complete("s", "2")) == "from-next"
    assert len(cli) == 1
    assert chain.usable() == ""  # the next AI is still usable
    assert "daily limit" in FallbackProvider([p], timeout=5, retries=0).usable()


# ---- providers --------------------------------------------------------------------------------- #
def test_openai_and_anthropic_are_built_only_with_their_keys() -> None:
    cfg = LLMCfg(provider="openai", fallback_chain=["anthropic"])
    assert isinstance(build_provider(cfg, {}), NullProvider)  # no keys: rules only, never a crash
    chain = build_provider(cfg, {"OPENAI_API_KEY": "sk-test", "ANTHROPIC_API_KEY": "ak-test"})
    assert [p.name for p in chain.providers] == ["openai", "anthropic"]
    assert chain.providers[0].base_url == "https://api.openai.com/v1"


def test_anthropic_provider_speaks_the_messages_api() -> None:
    from app.ai.anthropic import AnthropicProvider
    seen: dict = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["key"], seen["body"] = str(req.url), req.headers["x-api-key"], req.read().decode()
        return httpx.Response(200, json={"content": [{"type": "text", "text": "hello"}]})

    p = AnthropicProvider("https://api.anthropic.com", "ak-secret", "claude-haiku-5-5")
    p._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    assert run(p.complete("sys", "hi", json_mode=True)) == "hello"
    assert seen["url"] == "https://api.anthropic.com/v1/messages" and seen["key"] == "ak-secret"
    assert "single JSON object" in seen["body"]

    p._client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(401, json={})))
    with pytest.raises(LLMUnavailable, match="rejected the API key"):
        run(p.complete("sys", "hi"))


def test_the_settings_reject_unknown_providers_and_out_of_range_numbers(tmp_path) -> None:
    from app import app_settings as ui
    for bad in ({"llm.provider": "skynet"}, {"llm.fallback_chain": ["gemini", "skynet"]}, {"llm.claude_cli.agent_share": 101},
                {"llm.claude_cli.daily_limit": -1}):
        with pytest.raises(ValueError):
            ui.save(tmp_path, bad)
    ui.save(tmp_path, {"llm.provider": "openai", "llm.fallback_chain": ["anthropic", "claude_cli"], "llm.claude_cli.agent_share": 40})
    assert ui.load(tmp_path)["llm"]["claude_cli"]["agent_share"] == 40


def test_ai_keys_are_secrets_that_the_api_never_returns(tmp_path, monkeypatch) -> None:
    from app import app_settings as ui
    for n in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(n, raising=False)
    ui.save_secrets(tmp_path, {"OPENAI_API_KEY": "sk-very-secret", "ANTHROPIC_API_KEY": "ak-very-secret"})
    assert ui.secrets_set(tmp_path)["OPENAI_API_KEY"] is True
    assert "very-secret" not in str(ui.secrets_set(tmp_path)) and "very-secret" not in str(ui.flat(tmp_path))
    assert ((tmp_path / "app_secrets.json").stat().st_mode & 0o777) == 0o600
