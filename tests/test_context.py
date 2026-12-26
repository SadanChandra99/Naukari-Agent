from __future__ import annotations

import asyncio
from pathlib import Path

from app.agent import Agent
from app.ai.matcher import Matcher
from app.ai.qa_agent import QAAgent, Question
from app.config import QACfg, load_settings
from app.context import load_context
from app.jobs import JobPosting

ROOT = Path(__file__).resolve().parents[1]


def test_repo_context_file_has_a_compact_llm_brief():
    ctx = load_context(ROOT / "CONTEXT.md")
    assert ctx and "<!--" not in ctx.llm_brief and 0 < len(ctx.llm_brief) <= 2500
    brief = " ".join(ctx.llm_brief.lower().split())
    for must in ("any profession", "never", "candidate data", "not answerable"):
        assert must in brief, must
    for owner_specific in ("java", "hyderabad", "infosys", "product-based", "lpa", "spring"):  # the brief is shared by EVERY user
        assert owner_specific not in brief, owner_specific
    assert "password" not in ctx.full_text.lower().replace("passwords", "")  # no secrets in the context file


def test_missing_context_is_not_fatal(tmp_path):
    assert not load_context(tmp_path / "nope.md")
    assert not load_context(None)


def test_brief_falls_back_to_head_and_is_truncated(tmp_path):
    f = tmp_path / "c.md"
    f.write_text("line\n" * 2000)
    assert len(load_context(f, max_chars=300).llm_brief) <= 330


class _Spy:
    def __init__(self, reply):
        self.reply, self.system = reply, ""

    async def complete(self, system, prompt, **k):
        self.system = system
        return self.reply


def test_brief_reaches_qa_and_matcher_prompts(data, cfg, repo):
    brief = "OWNER WANTS PRODUCT COMPANIES ONLY"
    spy = _Spy('{"answerable": true, "answer": "Yes", "confidence": 0.9}')
    asyncio.run(QAAgent(QACfg(), repo, spy, brief).answer("me", data, Question("Comfortable with on-call?", "radio", ["Yes", "No"])))
    assert brief in spy.system and "TRUTHFULLY" in spy.system  # standing requirements never replace the truth rules

    spy2 = _Spy('{"score": 80, "reason": "x"}')
    j = JobPosting(job_id="1", url="u", title="Software Engineer", company="Z", skills=["Python", "Java", "Kotlin", "Spark"])
    asyncio.run(Matcher(spy2, brief).llm_score(j, data))
    assert brief in spy2.system


def test_agent_loads_the_context_from_settings():
    s = load_settings(ROOT / "config" / "config.example.yaml", env={})
    s.context_file = str(ROOT / "CONTEXT.md")
    a = Agent(s, repo=None, notifier=None, llm=None)  # constructors only wire objects; no I/O
    assert a.context.llm_brief and a.qa.context == a.context.llm_brief and a.matcher.context == a.context.llm_brief
