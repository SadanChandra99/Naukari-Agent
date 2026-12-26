"""Profile visibility: market demand shapes the ORDER of a user's real skills, and can never add a skill they lack."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
import yaml

from app.config import ProfileData, SearchCfg
from app.errors import ConfigError, LLMUnavailable
from app.jobs import JobPosting
from app.optimizer.market import aggregate, clean_title, scan_market
from app.optimizer.plan import apply_plan, build_plan, load_plan, polish, safe_text, save_plan


def job(i: int, title: str, skills: list[str]) -> JobPosting:
    return JobPosting(job_id=str(i), url=f"u{i}", title=title, skills=skills)


def marketer() -> ProfileData:
    return ProfileData(name="Priya Nair", total_experience_years=7.5, current_role="Senior Digital Marketing Manager",
                       current_company="BrightCart Retail", location="Mumbai", preferred_locations=["Mumbai", "Pune"],
                       target_roles=["Senior Digital Marketing Manager", "Growth Marketing Manager"],
                       skills=[{"name": "SEO", "years": 7}, {"name": "Google Analytics 4", "years": 4}, {"name": "HubSpot", "years": 3},
                               {"name": "Content Strategy", "years": None}, {"name": "Budget Management", "years": 3}],
                       education=[{"degree": "MBA", "field": "Marketing", "institution": "Symbiosis"}])


JOBS = [job(1, "Digital Marketing Manager - Mumbai (Remote)", ["SEO", "Google Ads", "Meta Ads", "Google Analytics"]),
        job(2, "Digital Marketing Manager", ["SEO", "Google Ads", "HubSpot"]),
        job(3, "Growth Marketing Manager", ["SEO", "Google Ads", "Content Strategy", "Salesforce"]),
        job(4, "Performance Marketing Lead", ["Google Ads", "Meta Ads", "Python"]),
        job(1, "duplicate id is counted once", ["SEO"])]


def test_aggregate_counts_each_listing_once_and_cleans_titles() -> None:
    st = aggregate(JOBS, ["Digital Marketing Manager"], ["Mumbai"])
    assert st.jobs_scanned == 4 and st.skills["SEO"] == 3 and st.skills["Google Ads"] == 4
    assert st.titles["Digital Marketing Manager"] == 2 and clean_title("Growth Lead (Remote) [Pune]") == "Growth Lead"


def test_plan_ranks_real_skills_by_demand_and_reports_gaps_without_claiming_them() -> None:
    d = marketer()
    plan = build_plan(d, aggregate(JOBS), ["Senior Digital Marketing Manager"])
    feat = [f["skill"] for f in plan["featured_skills"]]
    assert feat[0] == "SEO" and "HubSpot" in feat and "Content Strategy" in feat  # the user's own spellings
    gap_names = {g["skill"] for g in plan["gaps"]}
    assert {"Google Ads", "Meta Ads"} <= gap_names and "SEO" not in gap_names
    blob = " ".join([plan["headline"], plan["summary"], *plan["key_skills"]]).lower()
    assert not any(g.lower() in blob for g in gap_names)  # a skill the user lacks never reaches their profile text
    assert set(plan["key_skills"]) == {s.name for s in d.skills} and plan["key_skills"][0] == "SEO"
    assert 0 < plan["coverage_pct"] < 100


def test_headline_and_summary_use_only_cv_facts_and_fit_the_limits() -> None:
    plan = build_plan(marketer(), aggregate(JOBS))
    h, s = plan["headline"], plan["summary"]
    assert h.startswith("Senior Digital Marketing Manager") and "7+ Years Experience" in h and h.endswith("Mumbai") and len(h) <= 250
    assert "BrightCart Retail" in s and "MBA in Marketing" in s and "Growth Marketing Manager" in s and len(s) <= 1000
    assert "7.5" not in h + s  # years are floored, never inflated


def test_search_keyword_suggestions_stay_in_the_users_field() -> None:
    plan = build_plan(marketer(), aggregate(JOBS), ["Senior Digital Marketing Manager"])
    assert "Digital Marketing Manager" in plan["search_keywords"] and "Growth Marketing Manager" in plan["search_keywords"]
    assert "Python" not in " ".join(plan["search_keywords"])
    unrelated = aggregate([job(9, "Java Developer", ["Java"]), job(10, "Warehouse Supervisor", [])])
    assert build_plan(marketer(), unrelated)["search_keywords"] == []


def test_empty_market_and_empty_profile_give_notes_not_crashes() -> None:
    p = build_plan(ProfileData(name="X", total_experience_years=0), aggregate([]))
    assert p["headline"] == "" and p["summary"] == "" and p["coverage_pct"] == 0 and len(p["notes"]) >= 2


class FakeLLM:
    name = "fake"

    def __init__(self, reply: str = "", fail: bool = False) -> None:
        self.reply, self.fail = reply, fail

    async def complete(self, system, prompt, **k):
        if self.fail:
            raise LLMUnavailable("down")
        return self.reply


def test_llm_polish_is_accepted_only_when_it_adds_nothing_untrue() -> None:
    d = marketer()
    plan = build_plan(d, aggregate(JOBS))
    good = json.dumps({"headline": "Senior Digital Marketing Manager | 7+ Years | SEO, HubSpot, Google Analytics 4 | Mumbai",
                       "summary": "Digital marketer with 7+ years of experience in SEO and HubSpot, currently at BrightCart Retail."})
    out = asyncio.run(polish(plan, d, FakeLLM(good)))
    assert out["llm_polished"] and out["headline"].startswith("Senior Digital Marketing Manager | 7+")
    leak = json.dumps({"headline": "Marketing Manager | SEO, Google Ads, Meta Ads", "summary": "Expert in Google Ads."})  # gap skills
    assert not asyncio.run(polish(plan, d, FakeLLM(leak)))["llm_polished"]
    inflated = json.dumps({"headline": "Marketing Manager | 15+ Years | SEO", "summary": "10 years of SEO."})  # invented numbers
    out = asyncio.run(polish(plan, d, FakeLLM(inflated)))
    assert out["headline"] == plan["headline"] and out["summary"] == plan["summary"]
    assert asyncio.run(polish(plan, d, FakeLLM(fail=True))) == plan  # LLM down -> deterministic plan kept
    assert not safe_text("x" * 300, "", [], 250)


def test_scan_market_uses_the_users_own_titles_and_cities() -> None:
    seen = {}

    class Searcher:
        async def fetch_listings(self, page, cfg: SearchCfg, data):
            seen.update(keywords=cfg.keywords, locations=cfg.locations, pages=cfg.results_pages)
            return JOBS

    st = asyncio.run(scan_market(Searcher(), None, SearchCfg(), marketer()))
    assert seen == {"keywords": ["Senior Digital Marketing Manager", "Growth Marketing Manager"], "locations": ["Mumbai", "Pune"], "pages": 2}
    assert st.jobs_scanned == 4


def test_apply_writes_overrides_and_refuses_untrue_skills(tmp_path: Path) -> None:
    d = marketer()
    (tmp_path / "overrides.yaml").write_text("enabled: true\nsearch:\n  keywords: [Digital Marketing Manager]\n")
    res = apply_plan(tmp_path, d, headline="H" * 100, summary="S" * 200, skills=["SEO", "hubspot"], keywords=["Growth Marketing Manager", "digital marketing manager"])
    assert res["applied"] == ["headline", "summary", "skills", "keywords"]
    ov = yaml.safe_load((tmp_path / "overrides.yaml").read_text())
    assert ov["enabled"] is True and ov["profile_update"]["actions"] == {"edit_headline": True, "update_summary": True, "add_skills": True}
    assert ov["profile_update"]["skills_to_add"] == ["SEO", "hubspot"] and ov["profile_update"]["headline_variants"] == ["H" * 100]
    assert ov["search"]["keywords"] == ["Digital Marketing Manager", "Growth Marketing Manager", "digital marketing manager"]
    with pytest.raises(ConfigError, match="not on your profile"):
        apply_plan(tmp_path, d, skills=["SEO", "Google Ads"])
    with pytest.raises(ConfigError):
        apply_plan(tmp_path, d, headline="H" * 251)
    plan = build_plan(d, aggregate(JOBS))
    save_plan(tmp_path, plan)
    assert load_plan(tmp_path)["headline"] == plan["headline"] and load_plan(tmp_path / "missing") is None
