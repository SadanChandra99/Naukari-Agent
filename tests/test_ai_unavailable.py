"""No usable AI => the company-site flow runs on the built-in rules: zero LLM calls, one clear log line, never a crash."""
from __future__ import annotations



from app.ai import claude_run
from app.ai.claude_cli import ClaudeCliProvider, DailyBudget, usage_path
from app.ai.provider import NullProvider
from app.config import AgentApplyCfg, ClaudeCliCfg
from tests.test_agent_apply import FORM, LANDING, Env, FakeLLM, run  # noqa: F401 - FORM/LANDING for readability


class CountingNull(NullProvider):
    def __init__(self) -> None:
        self.attempts = 0

    async def complete(self, *a, **k):  # noqa: ANN002, ANN003
        self.attempts += 1
        return await super().complete(*a, **k)


class Unreachable(FakeLLM):
    def usable(self, purpose: str = "") -> str:
        return "ollama is not reachable"


def lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("AI unavailable")]


def test_provider_none_makes_no_llm_call_in_the_external_flow_and_says_so_once(data, repo, tmp_path, caplog) -> None:
    llm = CountingNull()
    e = Env(repo, data, tmp_path, llm, mode="hybrid")
    e.ext.qa.cfg.use_llm = False  # screening answers off as well: the flow must not touch the LLM at all
    with caplog.at_level("INFO"):
        r1, _ = run(e.run({"/apply": FORM}, job_id="1"))
        r2, _ = run(e.run({"/apply": FORM}, job_id="2"))
    assert r1.status == "applied" and r2.status == "applied"  # the rules still fill and submit
    assert llm.attempts == 0
    assert lines(caplog) == ["AI unavailable (no AI is selected): using rules"]  # one line for both jobs


def test_an_unreachable_or_misconfigured_provider_runs_the_rules(data, repo, tmp_path, caplog) -> None:
    llm = Unreachable([])
    e = Env(repo, data, tmp_path, llm, mode="agent")
    with caplog.at_level("INFO"):
        res, _ = run(e.run({"/apply": FORM}))
    assert res.status == "applied" and llm.calls == 0
    assert lines(caplog) == ["AI unavailable (ollama is not reachable): using rules"]


def test_a_spent_claude_budget_runs_the_rules_without_reaching_the_cli(data, repo, tmp_path, caplog, monkeypatch) -> None:
    calls: list[str] = []

    async def fake_cli(*a, **k):  # noqa: ANN002, ANN003
        calls.append("cli")
        return "{}"

    monkeypatch.setattr(claude_run, "run", fake_cli)
    monkeypatch.setattr(claude_run, "find", lambda c: "/fake/claude")
    claude = ClaudeCliProvider(ClaudeCliCfg(daily_limit=3), "", DailyBudget(usage_path(tmp_path / "d"), "UTC"))
    for _ in range(3):
        claude.budget.take()  # today's 3 calls are already used
    e = Env(repo, data, tmp_path, claude, mode="hybrid")
    with caplog.at_level("INFO"):
        res, _ = run(e.run({"/apply": FORM}))
    assert res.status == "applied" and calls == []
    assert lines(caplog) == ["AI unavailable (Claude daily limit of 3 calls reached): using rules"]


def test_the_agent_switched_off_in_settings_runs_the_rules(data, repo, tmp_path, caplog) -> None:
    llm = FakeLLM([])
    e = Env(repo, data, tmp_path, llm, mode="agent", cfg=AgentApplyCfg(enabled=False))
    with caplog.at_level("INFO"):
        res, _ = run(e.run({"/apply": FORM}))
    assert res.status == "applied" and llm.calls == 0
    assert lines(caplog) == ["AI unavailable (the AI agent is switched off in the settings): using rules"]


def test_a_user_who_chose_rules_gets_no_message_at_all(data, repo, tmp_path, caplog) -> None:
    e = Env(repo, data, tmp_path, NullProvider(), mode="rules")
    with caplog.at_level("INFO"):
        run(e.run({"/apply": FORM}))
    assert lines(caplog) == []


def test_the_message_is_repeated_only_when_the_reason_changes(data, repo, tmp_path, caplog) -> None:
    e = Env(repo, data, tmp_path, Unreachable([]), mode="agent")
    with caplog.at_level("INFO"):
        assert e.ext._agent_ready() is False and e.ext._agent_ready() is False
        e.ext.qa.llm = NullProvider()
        assert e.ext._agent_ready() is False
    assert len(lines(caplog)) == 2


def test_saving_the_ai_settings_switches_every_user_of_the_ai_not_just_the_agent() -> None:
    """Regression: Settings -> Save rebuilt `agent.llm` but matching, screening answers and the company-site agent kept the old
    (already closed) provider, so a newly chosen Claude was never called until the container restarted."""
    from app.agent import Agent
    from app.ai.matcher import Matcher
    from app.ai.provider import NullProvider
    from app.ai.qa_agent import QAAgent

    old, new = NullProvider(), NullProvider()
    agent = Agent.__new__(Agent)
    agent.llm, agent.matcher, agent.qa = old, Matcher(old, ""), QAAgent.__new__(QAAgent)
    agent.qa.llm = old
    agent.set_llm(new)
    assert agent.llm is new and agent.matcher.llm is new and agent.qa.llm is new
