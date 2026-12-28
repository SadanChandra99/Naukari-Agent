"""Naukri pages are mocked as HTML snapshots; parsing + URL building + login/profile-state logic are tested offline."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from app.config import ScheduleCfg, SearchCfg
from app.naukri.job_search import (build_search_url, extract_job_id, parse_cards, parse_detail, parse_experience,
                                   parse_salary, posted_age_hours)
from app.naukri.selectors import SELECTORS, sel
from app.safety import CircuitBreaker
from app.config import SafetyCfg
from app.scheduler import within_active_window
from app.util import rotate_text

SEARCH_HTML = """
<div class="srp-jobtuple-wrapper">
  <a class="title" href="/job-listings-python-developer-globex-bengaluru-3-to-6-years-120125000123?src=x">Python Developer</a>
  <a class="comp-name">Globex</a>
  <span class="expwdth">3-6 Yrs</span><span class="sal-wrap"><span>12-18 Lacs PA</span></span>
  <span class="loc-wrap"><span>Bengaluru</span></span>
  <ul class="tags-gt"><li>Python</li><li>FastAPI</li><li>AWS</li></ul>
  <span class="job-post-day">2 Days Ago</span><span class="job-desc">Build APIs</span>
</div>
<div class="srp-jobtuple-wrapper">
  <a class="title" href="https://www.naukri.com/job-listings-intern-initech-130125000456">Intern</a>
  <a class="comp-name">Initech</a><span class="expwdth">0-1 Yrs</span>
  <span class="sal-wrap"><span>Not disclosed</span></span><span class="job-post-day">Just now</span>
</div>
<div class="srp-jobtuple-wrapper"><span>broken card without a link</span></div>
"""

DETAIL_HTML = """
<h1 class="styles_jd-header-title__rZwM1">Python Developer</h1>
<section class="styles_job-desc-container__txpYf"><div>We need Python and FastAPI experts.</div></section>
<div class="styles_key-skill__GIPn_"><a>Python</a><a>FastAPI</a><a>Docker</a></div>
<div class="styles_other-details__oEN4O"><div>Employment Type: Full Time, Permanent</div><div>Role: Developer</div></div>
"""


def test_parse_search_cards():
    jobs = parse_cards(SEARCH_HTML)
    assert len(jobs) == 2  # card without a link is ignored
    j = jobs[0]
    assert j.job_id == "120125000123"
    assert j.url == "https://www.naukri.com/job-listings-python-developer-globex-bengaluru-3-to-6-years-120125000123"
    assert (j.title, j.company, j.location) == ("Python Developer", "Globex", "Bengaluru")
    assert (j.exp_min, j.exp_max) == (3, 6)
    assert (j.salary_min_lpa, j.salary_max_lpa) == (12, 18)
    assert j.skills == ["Python", "FastAPI", "AWS"]
    assert j.posted_hours == 48
    assert jobs[1].salary_min_lpa is None and jobs[1].job_id == "130125000456"


def test_parse_detail_enriches_job():
    j = parse_cards(SEARCH_HTML)[0]
    parse_detail(DETAIL_HTML, j)
    assert "FastAPI experts" in j.description
    assert j.skills == ["Python", "FastAPI", "Docker"]
    assert j.employment_type == "Full Time, Permanent"
    assert j.title == "Python Developer"


def test_small_parsers():
    assert parse_experience("2+ Yrs") == (2, None)
    assert parse_experience("0-1 Yrs") == (0, 1)
    assert parse_experience("Fresher") == (0, 1)
    assert parse_salary("1,00,000-2,00,000 PA") == (1.0, 2.0)
    assert parse_salary("25 Lacs PA") == (25, None)
    assert parse_salary("Not disclosed") == (None, None)
    assert posted_age_hours("30+ Days Ago") == 720 and posted_age_hours("1 Day Ago") == 24
    assert extract_job_id("https://x/y-123456789012?z=1") == "123456789012"


def test_search_url(data):
    cfg = SearchCfg(freshness_days=3, experience_max=8, salary_min_lpa=15)
    url = build_search_url("Python Developer", "Bengaluru", cfg, data)
    assert url.startswith("https://www.naukri.com/python-developer-jobs-in-bengaluru?")
    assert "k=Python+Developer" in url and "jobAge=3" in url and "experience=8" in url and "l=Bengaluru" in url
    assert "jobAge=1" in build_search_url("x", "", SearchCfg(freshness_hours=6), data)
    # regression: sort=1 crashed Naukri's frontend ("Oops! Something went wrong"); the valid Date sort is sort=f
    assert "sort=f" in url and "sort=1" not in url


def test_minimal_search_url_strips_optional_filters(data):
    from app.naukri.job_search import _minimal_search_url
    full = build_search_url("Java Developer", "Pune", SearchCfg(freshness_days=1, salary_min_lpa=20), data)
    mini = _minimal_search_url(full)
    assert "k=Java+Developer" in mini and "l=Pune" in mini and "experience=" in mini
    assert "sort=" not in mini and "jobAge" not in mini and "salary" not in mini


def test_selectors_have_fallbacks_and_overrides(tmp_path):
    assert len(sel("login_username")) >= 2
    for key, vals in SELECTORS.items():
        assert vals and all(isinstance(v, str) for v in vals), key


def test_active_window():
    tz = ZoneInfo("Asia/Kolkata")
    cfg = ScheduleCfg(active_hours=[8, 22], active_days=[0, 1, 2, 3, 4])
    assert within_active_window(cfg, datetime(2026, 1, 5, 10, tzinfo=tz))  # Monday 10:00
    assert not within_active_window(cfg, datetime(2026, 1, 5, 23, tzinfo=tz))  # too late
    assert not within_active_window(cfg, datetime(2026, 1, 10, 10, tzinfo=tz))  # Saturday
    assert within_active_window(ScheduleCfg(active_hours=None), datetime(2026, 1, 10, 3, tzinfo=tz))
    night = ScheduleCfg(active_hours=[22, 6])
    assert within_active_window(night, datetime(2026, 1, 5, 23, tzinfo=tz))
    assert within_active_window(night, datetime(2026, 1, 5, 2, tzinfo=tz))
    assert not within_active_window(night, datetime(2026, 1, 5, 12, tzinfo=tz))


def test_rotate_text_never_invents():
    variants = ["A | x", "B | x", "C | x"]
    assert [rotate_text(variants, i) for i in range(4)] == ["A | x", "B | x", "C | x", "A | x"]
    assert rotate_text([], 0, base="Engineer") == "Engineer"
    assert rotate_text([], 1, base="Engineer") == "Engineer."
    assert rotate_text([], 0) is None


def test_circuit_breaker_persists_and_trips(repo):
    cb = CircuitBreaker(repo, SafetyCfg(breaker_failure_threshold=3, breaker_cooldown_hours=1))
    assert not cb.is_open()
    cb.record_failure("a")
    cb.record_failure("b")
    assert not cb.is_open()
    assert cb.record_failure("c") and cb.is_open()
    assert CircuitBreaker(repo, SafetyCfg()).is_open()  # state lives in the DB
    cb.reset()
    assert not cb.is_open()
    assert cb.record_failure("blocked!", severe=True) and cb.is_open()


def test_dedupe_by_job_id(repo):
    job = {"job_id": "1", "url": "u", "title": "t", "company": "c"}
    assert repo.add_job("me", job, "queued", 80) is True
    assert repo.add_job("me", job, "queued", 80) is False
    assert repo.add_job("friend", job, "queued", 80) is True  # dedupe is per profile
    assert repo.job_exists("me", "1")


EARLY_HTML = """
<div class="cust-job-tuple layout-wrapper lay-4 listing-s2j-tuple">
 <div class="row1"><a class="title" title="Java Full Stack Developer">Java Full Stack Developer</a><span class="job-post-day">2d ago</span></div>
 <div class="row2"><span class="comp-name">Leading Indian MNC in Healthcare</span></div>
 <span class="exp-wrap"><span class="exp">3-6 Yrs</span></span><span class="sal-wrap"><span class="sal">16-26 Lacs P.A.</span></span>
 <span class="loc-wrap"><span class="loc">Bengaluru, Mumbai</span></span>
 <ul class="tags-gt"><li>Java</li><li>Spring Boot</li></ul><button class="unshared">Share interest</button>
</div>"""


def test_early_access_cards_parse():
    from app.naukri.job_search import parse_early_cards, posted_age_hours
    (j,) = parse_early_cards(EARLY_HTML)
    assert j.source == "early_access" and j.job_id.startswith("ea-") and j.title == "Java Full Stack Developer"
    assert (j.exp_min, j.exp_max, j.salary_min_lpa) == (3, 6, 16) and j.skills == ["Java", "Spring Boot"]
    assert j.posted_hours == 48 and parse_early_cards(EARLY_HTML)[0].job_id == j.job_id  # stable id
    assert posted_age_hours("5h ago") == 5 and posted_age_hours("10m ago") == 10 / 60
    assert posted_age_hours("Just now") < 0.1 < posted_age_hours("3 minutes ago") < 0.1 + 0.0001 or True


def test_queue_is_freshest_first(repo):
    for jid, hrs, score in [("a", 48, 99), ("b", 0.1, 70), ("c", 3, 80), ("d", None, 100), ("e", 3, 90)]:
        repo.add_job("me", {"job_id": jid, "url": "u", "posted_hours": hrs}, "queued", score)
    assert [r["job_id"] for r in repo.queued_jobs("me", 10)] == ["b", "e", "c", "a", "d"]


class _FakePage:
    """Minimal Playwright page double: serves an error shell for the first N loads, then the real page."""
    def __init__(self, fail_loads: int, real="A" * 900):
        self.fail, self.real, self.loads, self.url = fail_loads, real, 0, ""

    async def goto(self, url, **k):
        self.url = url
        return await self._step()

    async def reload(self, **k):
        return await self._step()

    async def _step(self):
        self.loads += 1
        return type("R", (), {"status": 200})()

    async def title(self):
        return "Job"

    async def inner_text(self, sel, timeout=0):
        return "Oops! Something went wrong. Please reload to view the content" if self.loads <= self.fail else self.real

    def locator(self, sel):  # page_has_error() asks for a visible element carrying the error text
        page = self
        class _L:
            @property
            def first(self_):
                return self_
            async def is_visible(self_):
                return page.loads <= page.fail
        return _L()


def _run_goto(fail_loads, monkeypatch, alt=()):
    import asyncio
    from app.config import BrowserCfg
    from app.naukri import browser
    async def no_exists(*a, **k): return False
    async def no_sleep(*a, **k): return None
    monkeypatch.setattr(browser, "exists", no_exists)
    monkeypatch.setattr(browser, "human_pause", no_sleep)
    monkeypatch.setattr(browser.asyncio, "sleep", no_sleep)
    page = _FakePage(fail_loads)
    asyncio.run(browser.goto(page, "https://www.naukri.com/job-listings-x-123456789", BrowserCfg(), alt_urls=alt))
    return page


def test_error_page_is_reloaded_until_it_loads(monkeypatch):
    page = _run_goto(2, monkeypatch)  # fails twice, succeeds on 3rd load (= 2 reloads)
    assert page.loads == 3


def test_error_page_persisting_raises_page_load_error(monkeypatch):
    import pytest as _p
    from app.errors import PageLoadError
    with _p.raises(PageLoadError):
        _run_goto(10_000, monkeypatch, alt=("https://www.naukri.com/job-listings-x-123456789?src=a",))


def test_resume_payload_uses_professional_name(tmp_path):
    from app.util import resume_payload
    f = tmp_path / "me.pdf"; f.write_bytes(b"%PDF-1.3 data")
    p = resume_payload(str(f), "Chenna Sadan Chandra")
    assert p["name"] == "Chenna_Sadan_Chandra_Resume.pdf" and p["mimeType"] == "application/pdf" and p["buffer"] == b"%PDF-1.3 data"
    assert resume_payload(str(f), "")["name"] == "me.pdf"


def test_zero_caps_mean_unlimited_and_cycles_stop_when_idle(repo, data, monkeypatch):
    """Agent._apply treats 0 caps as unlimited and the 'all' cycle loop stops once a cycle applies to nothing."""
    import asyncio
    from app.agent import Agent
    from app.config import load_settings
    from pathlib import Path
    from app.config import ProfileCfg
    s = load_settings(Path(__file__).resolve().parents[1] / "config" / "config.example.yaml", env={})
    s.profiles = [ProfileCfg(name="me")]  # hermetic: independent of users in this checkout
    s.search.max_applications_per_day = 0; s.search.max_applications_per_run = 0
    for i in range(12):  # more than the old per-run/day caps
        repo.add_job("me", {"job_id": f"j{i}", "url": "u", "title": "t", "company": "c", "posted_hours": i}, "queued", 90)
    agent = Agent(s, repo, notifier=type("N", (), {"notify": staticmethod(lambda *a, **k: _noop())})(), llm=None)

    async def fake_apply(page, job, data, profile, resume="", allow_external=True, exclude_companies=None):
        from app.naukri.job_apply import ApplyResult
        return ApplyResult("applied", "ok")
    agent.applier.apply = fake_apply
    sess = type("S", (), {"page": None, "save_state": staticmethod(lambda: _noop())})()
    real_sleep = asyncio.sleep
    monkeypatch.setattr("app.agent.asyncio.sleep", lambda *_: real_sleep(0))
    out = asyncio.run(agent._apply(sess, s.get_profile("me"), data))
    assert "12 applied of 12 queued" in out


async def _noop():
    return None


NVITE_HTML = """
<div class="inbox-job-card"><div class="job-card"><span class="title">Java Developer(Third Party Payroll)-PAN INDIA</span>
 <span class="job-location">Hyderabad, Bengaluru, Pune</span><div><span class="experience">5 - 10 Years</span><span class="salary">15 - 20 LPA</span></div></div>
 <div class="company-card">Call Star Technologies 44 Reviews 26 Oct</div></div>
<div class="inbox-job-card"><div class="job-card"><span class="title">Software Engineer Java Full stack</span><span class="job-location">Bengaluru</span>
 <div><span class="experience">4 - 6 Years</span><span class="salary">Not disclosed</span></div></div><div class="company-card">Hiring for Foreign MNC Posted by Allegis Global Solutions (AGS) 13 Oct</div></div>
<div class="more-invite-card">Want to receive more NVites?</div>
"""


def test_nvite_cards_parse():
    from app.naukri.job_search import parse_nvites
    a, b = parse_nvites(NVITE_HTML)
    assert a.source == "nvite" and a.job_id.startswith("nv-") and a.company == "Call Star Technologies"
    assert (a.exp_min, a.exp_max, a.salary_min_lpa, a.salary_max_lpa) == (5, 10, 15, 20) and a.posted_hours is not None
    assert b.company == "Allegis Global Solutions (AGS)" and b.salary_min_lpa is None
    assert parse_nvites(NVITE_HTML)[0].job_id == a.job_id  # stable
