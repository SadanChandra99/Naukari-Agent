from __future__ import annotations

import asyncio

from app.ai.matcher import Matcher
from app.errors import LLMUnavailable
from app.jobs import JobPosting


def job(**kw) -> JobPosting:
    base = dict(job_id="1", url="https://naukri.com/j-1", title="Python Developer", company="Globex",
                location="Bengaluru", exp_min=3, exp_max=6, skills=["Python", "FastAPI", "AWS", "Docker"],
                description="Build backend services", posted_hours=24)
    base.update(kw)
    return JobPosting(**base)


class FakeLLM:
    def __init__(self, score=None, fail=False):
        self.score, self.fail, self.calls = score, fail, 0

    async def complete(self, *a, **k):
        self.calls += 1
        if self.fail:
            raise LLMUnavailable("down")
        return f'{{"score": {self.score}, "reason": "x"}}'


def run(coro):
    return asyncio.run(coro)


def test_strong_match_passes_without_llm(data, cfg):
    llm = FakeLLM(0)
    res = run(Matcher(llm).evaluate(job(), data, cfg))
    assert res.passed and res.score >= 85
    assert llm.calls == 0  # clear-cut cases never pay for an LLM call


def test_weak_match_fails_without_llm(data, cfg):
    j = job(title="Embedded C Engineer", skills=["C", "RTOS", "Embedded", "Verilog"], exp_min=3, exp_max=6)
    llm = FakeLLM(100)
    res = run(Matcher(llm).evaluate(j, data, cfg))
    assert not res.passed and res.score < 55
    assert llm.calls == 0


def test_borderline_uses_llm_and_blends(data, cfg):
    j = job(skills=["Python", "FastAPI", "Kotlin", "Spark"], title="Python Engineer")
    rule, _ = Matcher().rule_score(j, data, cfg)
    assert cfg.min_match_score - cfg.borderline_margin <= rule < cfg.min_match_score + cfg.borderline_margin
    llm = FakeLLM(95)
    res = run(Matcher(llm).evaluate(j, data, cfg))
    assert llm.calls == 1 and res.llm_score == 95
    assert res.score == round(0.4 * rule + 0.6 * 95, 1)
    assert res.passed


def test_borderline_falls_back_to_rules_if_llm_down(data, cfg):
    j = job(skills=["Python", "FastAPI", "Kotlin", "Spark"], title="Python Engineer")
    res = run(Matcher(FakeLLM(fail=True)).evaluate(j, data, cfg))
    assert res.llm_score is None and res.score == res.rule_score


def test_no_llm_mode(data, cfg):
    assert run(Matcher(None).evaluate(job(), data, cfg)).passed


def test_hard_filters(data, cfg):
    m = Matcher()
    assert "exclude keyword" in m.hard_filters(job(title="Python Intern"), data, cfg)
    assert "exclude keyword" in m.hard_filters(job(description="this is an unpaid role"), data, cfg)
    assert m.hard_filters(job(external_apply=True), data, cfg) == ""  # company-site jobs are followed by default
    cfg.apply_on_company_site = False
    assert "apply-on-company-site" in m.hard_filters(job(external_apply=True), data, cfg)
    cfg.apply_on_company_site = True
    assert m.hard_filters(job(), data, cfg) == ""

    cfg.company_blacklist = ["globex"]
    assert "blacklisted" in m.hard_filters(job(), data, cfg)
    cfg.company_blacklist = []

    cfg.whitelist_only, cfg.company_whitelist = True, ["Initech"]
    assert "whitelist" in m.hard_filters(job(), data, cfg)
    assert m.hard_filters(job(company="Initech Corp"), data, cfg) == ""
    cfg.whitelist_only = False


def test_experience_salary_location_freshness_filters(data, cfg):
    m = Matcher()
    assert "requires" in m.hard_filters(job(exp_min=10, exp_max=15), data, cfg)
    assert "max" in m.hard_filters(job(exp_min=0, exp_max=1), data, cfg)
    cfg.salary_min_lpa = 20
    assert "below minimum" in m.hard_filters(job(salary_min_lpa=8, salary_max_lpa=12), data, cfg)
    assert m.hard_filters(job(salary_min_lpa=None, salary_max_lpa=None), data, cfg) == ""  # undisclosed is fine
    assert "location mismatch" in m.hard_filters(job(location="Kolkata"), data, cfg)
    assert m.hard_filters(job(location="Bangalore, Chennai"), data, cfg) == ""  # alias of Bengaluru
    assert m.hard_filters(job(location="Remote"), data, cfg.model_copy(update={"salary_min_lpa": None})) == ""
    assert "freshness" in m.hard_filters(job(posted_hours=24 * 10, posted_text="10 Days Ago"), data, cfg)


def test_whitelist_bonus(data, cfg):
    base, _ = Matcher().rule_score(job(), data, cfg)
    cfg.company_whitelist = ["Globex"]
    boosted, reasons = Matcher().rule_score(job(), data, cfg)
    assert boosted == min(100, base + 10) and any("preferred" in r for r in reasons)


def test_service_companies_blocked_product_preferred_and_pay_bonus(data, cfg):
    m = Matcher()
    cfg.company_blacklist = ["Infosys", "TCS", "Tata Consultancy Services"]
    for c in ("Infosys Limited", "TCS", "Tata Consultancy Services Ltd"):
        assert "blacklisted" in m.hard_filters(job(company=c), data, cfg), c
    assert m.hard_filters(job(company="Etcsoft Labs"), data, cfg) == ""  # whole-word match: 'tcs' is not inside 'Etcsoft'
    cfg.company_whitelist = ["Atlassian"]
    base, _ = m.rule_score(job(company="Randomco", salary_max_lpa=None), data, cfg.model_copy(update={"company_whitelist": []}))
    data = data.model_copy(update={"expected_ctc_lpa": 20})  # pay is judged against THIS candidate's expectation
    boosted, reasons = m.rule_score(job(company="Atlassian", salary_max_lpa=40), data, cfg)
    assert boosted == min(100, base + 10 + 8) and any("pay 40" in r for r in reasons)
    no_ref = data.model_copy(update={"expected_ctc_lpa": None, "current_ctc_lpa": None})
    assert not any("pay" in r for r in m.rule_score(job(salary_max_lpa=40), no_ref, cfg)[1])  # no expectation -> no pay bonus
