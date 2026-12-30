"""LinkedIn module (real Chromium against a local fake of linkedin.com + an employer site; no network, no real LinkedIn)."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from app.ai.matcher import Matcher
from app.ai.qa_agent import QAAgent
from app.config import ProfileCfg, QACfg, SearchCfg, Settings
from app.db import models as m
from app.errors import AgentError, BlockedError, ChallengeRequired, ConfigError
from app.jobs import JobPosting
from app.linkedin import guard
from app.linkedin.ats import detect_vendor
from app.linkedin.easy_apply import EasyApplier
from app.linkedin.external_handoff import ExternalHandoff
from app.linkedin.job_search import LinkedInSearcher, build_search_url, experience_levels, job_page_url, li_job_id, parse_cards, parse_detail, posted_hours, time_filter
from app.linkedin.runner import LinkedInRunner
from app.linkedin.session import LinkedInSession, ensure_login, url_is_logged_out
from app.naukri.external_apply import ExternalApplier
from tests.li_mock import JOBS, LinkedInMock, detail_html, results_html

pytest.importorskip("playwright.async_api")


class _N:
    def __init__(self) -> None:
        self.sent: list[tuple] = []

    async def notify(self, *a, **k):
        self.sent.append(a)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    async def no_sleep(*a, **k):
        return None
    monkeypatch.setattr("app.naukri.browser.human_sleep", no_sleep)


def make(tmp_path: Path, **search):
    s = Settings()
    s.storage.data_dir = str(tmp_path / "data")
    s.browser.headless = True
    s.browser.delay_min_seconds, s.browser.delay_max_seconds = 0, 0.01
    folder = tmp_path / "me"
    folder.mkdir(exist_ok=True)
    (folder / ".env").write_text("LINKEDIN_EMAIL=me@x.com\nLINKEDIN_PASSWORD=pw\n")
    resume = tmp_path / "cv.pdf"
    resume.write_bytes(b"%PDF-1.3 test")
    (folder / "profile_data.yaml").write_text(  # hermetic: never depend on a user folder in the checkout
        "name: Test User\nemail: t@example.com\nphone: '9999999999'\ntotal_experience_years: 5\nlocation: Bengaluru\n"
        "current_company: Acme\ncurrent_role: Senior Software Engineer\ncurrent_ctc_lpa: 18\nexpected_ctc_lpa: 24\nnotice_period_days: 30\n"
        "preferred_locations: [Hyderabad, Pune]\nwilling_to_relocate: true\n"
        "skills: [{name: Python, years: 5}, {name: FastAPI, years: 3}, {name: AWS, years: 3}, {name: Docker, years: 2.5}, {name: Machine Learning, years: 0}]\n"
        "education: [{degree: B.Tech, field: Computer Science}]\ncustom_answers: [{match: authorized to work, answer: 'Yes'}]\n")
    prof = ProfileCfg(name="me", folder=str(folder), resume_path=str(resume), profile_data_path=str(folder / "profile_data.yaml"),
                      search={"li_enabled": True, "keywords": ["Python Developer"], "locations": ["Bengaluru"],
                              "delay_between_applications_seconds": [0, 0], "min_match_score": 70, **search})
    s.profiles = [prof]
    return s, prof


async def with_session(s, prof, mock, fn):
    async with LinkedInSession(s, prof) as sess:
        await sess.context.route("**/*", mock.handler)
        return await fn(sess)


# ------------------------------------------------------------------------------------------------ pure parsing / URLs
def test_ids_are_namespaced_and_times_parse():
    assert li_job_id("4012345678") == "li:4012345678" and li_job_id("https://x/jobs/view/123456789/") == "li:123456789"
    assert posted_hours("2 hours ago") == 2 and posted_hours("Reposted 3 days ago") == 72 and posted_hours("1 week ago") == 168
    assert posted_hours("2 months ago") == 24 * 60 and posted_hours("") is None
    assert time_filter(1) == "r86400" and time_filter(3) == "r604800" and time_filter(30) == "r2592000" and time_filter(None, 6) == "r86400"
    assert experience_levels(0.5) == ["internship", "entry"] and experience_levels(5) == ["associate", "mid-senior"]


def test_search_url_uses_the_users_own_titles_modes_and_levels(data):
    cfg = SearchCfg(li_work_modes=["remote", "hybrid"], li_experience_levels=[], li_easy_apply=True, li_external_apply=True)
    url = build_search_url("Product Manager", "Mumbai", cfg, data, page_no=2, days=1)
    assert "keywords=Product+Manager" in url and "location=Mumbai" in url and "f_TPR=r86400" in url and "sortBy=DD" in url
    assert "f_WT=2,3" in url and "f_E=3,4" in url and "start=25" in url and "f_AL" not in url  # both apply paths on: no Easy-Apply-only filter
    assert "f_AL=true" in build_search_url("x", "", SearchCfg(li_external_apply=False), data)


def test_cards_and_detail_parse_from_the_current_layout():
    jobs = parse_cards(results_html(["1001", "1002", "1005"]))
    assert [j.job_id for j in jobs] == ["li:1001", "li:1002", "li:1005"] and jobs[0].url.endswith("/jobs/view/1001/")
    assert (jobs[0].title, jobs[0].company, jobs[0].location) == ("Python Developer", "Acme", "Bengaluru, India")  # not the duplicated hidden title text
    assert jobs[0].posted_hours == 2 and jobs[1].posted_hours == 5 and all(j.platform == "linkedin" for j in jobs)
    assert jobs[0].apply_type == ""  # the real cards carry no Easy Apply badge: the detail pane decides
    bare = job_page_url(jobs[0])  # a job with no stored search address: still opened inside a search (the bare form shows only the Jobs banner)
    assert bare.startswith("https://www.linkedin.com/jobs/search-results/?currentJobId=1001") and "keywords=Python+Developer" in bare
    easy = parse_detail(detail_html("1001"), jobs[0])
    assert easy.apply_type == "easy_apply" and easy.work_mode == "hybrid" and "FastAPI" in easy.description and easy.employment_type == "Full-time"
    ext = parse_detail(detail_html("1002"), jobs[1])
    assert ext.apply_type == "external" and ext.company == "Globex" and ext.location == "Bengaluru, India" and ext.posted_hours == 5
    assert parse_detail(detail_html("1004"), JobPosting(job_id="li:1004", url="u")).already_applied


def test_cards_and_detail_parse_from_the_older_layout():
    jobs = parse_cards(results_html(["1001", "1002"], "legacy"))
    assert [j.job_id for j in jobs] == ["li:1001", "li:1002"] and jobs[0].apply_type == "easy_apply" and jobs[0].company == "Acme" and jobs[1].apply_type == ""
    j = parse_detail(detail_html("1002", "legacy"), jobs[1])
    assert j.apply_type == "external" and j.work_mode == "hybrid" and "FastAPI" in j.description
    assert parse_detail(detail_html("1001", "legacy"), JobPosting(job_id="li:1001", url="u")).apply_type == "easy_apply"
    assert parse_detail(detail_html("1004", "legacy"), JobPosting(job_id="li:1004", url="u")).already_applied


REAL = sorted((Path(__file__).resolve().parents[1] / "data" / "debug").glob("linkedin-no-cards-*.html"))


@pytest.mark.skipif(not REAL, reason="no LinkedIn snapshots on this computer (data/debug/linkedin-*.html)")
def test_every_real_snapshot_on_this_computer_parses():
    """Local-only: pages the app itself saved from the real linkedin.com. Pages that show results must yield cards; "No results found" pages yield none."""
    checked = 0
    for f in REAL:
        html = f.read_text(encoding="utf-8", errors="ignore")
        cards = parse_cards(html)
        if "No results found" in html and not cards:
            continue  # a genuinely empty search: nothing to parse is the right answer
        checked += 1
        assert len(cards) >= 10 and len({c.job_id for c in cards}) == len(cards), f.name
        assert all(c.title and c.company and c.location and c.title not in c.company for c in cards), f.name
        if m := re.search(r"/jobs/view/(\d+)", html):
            d = parse_detail(html, JobPosting(job_id=f"li:{m[1]}", url="u", platform="linkedin"))
            assert d.title and d.company and len(d.description) > 200 and d.apply_type in ("external", "easy_apply"), f.name
    if not checked:
        pytest.skip("only empty-result snapshots are left on this computer")


def test_ats_vendor_detection():
    for url, vendor in (("https://acme.wd5.myworkdayjobs.com/en-US/x", "workday"), ("https://boards.greenhouse.io/acme/jobs/1", "greenhouse"),
                        ("https://jobs.lever.co/acme/1/apply", "lever"), ("https://jobs.ashbyhq.com/acme", "ashby"),
                        ("https://careers.smartrecruiters.com/Acme/1", "smartrecruiters"), ("https://careers.acme.example/x", "")):
        assert detect_vendor(url) == vendor


# ------------------------------------------------------------------------------------------------ the read-only guarantee
@pytest.mark.parametrize("text", ["Connect", "Follow Acme", "Send message", "Message", "Like", "Comment", "Post", "Share", "Edit profile",
                                  "Add skill", "Open to work", "Try Premium", "Withdraw", "Endorse", "Report this job", "Save changes"])
def test_guard_refuses_anything_that_touches_the_profile_or_other_people(text):
    with pytest.raises(guard.ForbiddenAction):
        guard.check_text(text)


@pytest.mark.parametrize("text", ["Easy Apply", "Apply", "Next", "Review", "Submit application", "Dismiss", "Discard", "Done", "Continue",
                                  "Continue to next step", "Review your application"])
def test_guard_allows_the_controls_applying_needs(text):
    guard.check_text(text)


def test_guard_refuses_profile_edit_links_and_messaging():
    for href in ("/in/someone/edit/intro/", "/messaging/thread/1", "/mynetwork/", "/premium/products", "/feed/update/urn:li:activity:1"):
        with pytest.raises(guard.ForbiddenAction):
            guard.check_text("ok", href)


def test_apply_button_is_judged_by_its_leading_words_not_the_job_title():
    assert guard.APPLY_LABEL.match("Easy Apply to Community Manager - Connect Team") and guard.APPLY_LABEL.match("Apply to Post Editor")
    assert not guard.APPLY_LABEL.match("Connect with Alex")


def test_every_click_in_the_linkedin_module_goes_through_the_guard():
    """No module may click on linkedin.com directly: only guard.li_click does. (uncheck() is allowed: it only clears Follow-company.)"""
    root = Path(__file__).resolve().parents[1] / "app" / "linkedin"
    for f in root.glob("*.py"):
        if f.name in ("guard.py", "ats.py"):  # ats.py clicks on employer sites only, never on linkedin.com
            continue
        src = re.sub(r"#.*", "", f.read_text())
        assert not re.search(r"\.click\(|\.dblclick\(|\.press\(|\.check\(|\.set_checked\(|\.fill\(", src), f"{f.name} bypasses the click guard"


# ------------------------------------------------------------------------------------------------ login
def test_login_success_reuse_wrong_password_and_challenge(tmp_path):
    async def go(password: str, logged_in: bool = False, headless: bool = True):
        s, prof = make(tmp_path)
        s.browser.headless = headless
        (Path(prof.folder) / ".env").write_text(f"LINKEDIN_EMAIL=me@x.com\nLINKEDIN_PASSWORD={password}\n")
        mock = LinkedInMock(password="pw", logged_in=logged_in)

        async def fn(sess):
            await ensure_login(sess, s, _N())
            return sess.state_path
        return await with_session(s, prof, mock, fn), mock

    path, mock = asyncio.run(go("pw"))
    assert mock.logged_in and path.name == "linkedin_state.json" and path.exists() and oct(path.stat().st_mode)[-3:] == "600"
    _, again = asyncio.run(go("whatever", logged_in=True))  # already signed in: no login form needed
    assert not any(r.endswith("/login") for r in again.requests)
    with pytest.raises(ChallengeRequired, match="rejected the login"):
        asyncio.run(go("wrong"))
    with pytest.raises(ChallengeRequired, match="security check"):  # never solved, never bypassed: handed to the human
        asyncio.run(go("challenge"))


def test_login_works_with_the_markup_linkedin_serves_today_and_never_clicks_a_social_login(tmp_path):
    """Regression: the real page has random ids, type=email, a <span> inside each button and 'Sign in with Microsoft/Apple' BEFORE 'Sign in'."""
    s, prof = make(tmp_path)
    mock = LinkedInMock(password="pw", login_style="new")

    async def fn(sess):
        await ensure_login(sess, s, _N())
        return True
    assert asyncio.run(with_session(s, prof, mock, fn)) and mock.logged_in
    assert mock.sso_clicked is False  # a loose "Sign in" selector would have clicked Microsoft / Apple


@pytest.mark.parametrize("style", ["legacy"])
def test_login_still_works_with_the_older_markup(tmp_path, style):
    s, prof = make(tmp_path)
    mock = LinkedInMock(password="pw", login_style=style)
    asyncio.run(with_session(s, prof, mock, lambda sess: ensure_login(sess, s, _N())))
    assert mock.logged_in


@pytest.mark.parametrize("feed_style", ["classic", "hashed", "bare"])
def test_signed_in_is_recognised_without_depending_on_linkedins_class_names(tmp_path, feed_style):
    """LinkedIn renames its nav markup on every release: links, then the URL itself, are enough to know we are signed in."""
    from app.linkedin.session import is_logged_in, li_goto
    s, prof = make(tmp_path)

    async def fn(sess):
        await li_goto(sess.page, "https://www.linkedin.com/feed/", s.browser)
        return await is_logged_in(sess.page, 1500)
    assert asyncio.run(with_session(s, prof, LinkedInMock(logged_in=True, feed_style=feed_style), fn)) is True


def test_a_signed_out_page_is_never_mistaken_for_signed_in(tmp_path):
    from app.linkedin.session import is_logged_in, li_goto
    s, prof = make(tmp_path)

    async def fn(sess):
        await li_goto(sess.page, "https://www.linkedin.com/feed/", s.browser)  # logged-out feed: welcome page with a Join link
        return await is_logged_in(sess.page, 1000)
    assert asyncio.run(with_session(s, prof, LinkedInMock(logged_in=False, feed_style="bare"), fn)) is False


def test_a_failed_login_saves_a_snapshot_to_debug_with_the_path_in_the_error(tmp_path):
    from app.linkedin.session import set_debug_dir
    s, prof = make(tmp_path)
    set_debug_dir(tmp_path / "debug")
    (Path(prof.folder) / ".env").write_text("LINKEDIN_EMAIL=me@x.com\nLINKEDIN_PASSWORD=wrong\n")
    with pytest.raises(ChallengeRequired) as e:
        asyncio.run(with_session(s, prof, LinkedInMock(password="pw"), lambda sess: ensure_login(sess, s, _N())))
    assert "rejected the login" in str(e.value)

    async def gone(route):  # logged out like the real site (feed -> /login), and a login page with none of the expected controls
        if "/feed" in route.request.url:
            return await route.fulfill(status=302, headers={"location": "https://www.linkedin.com/login/"})
        await route.fulfill(status=200, content_type="text/html", body="<html><body><h1>Something new</h1></body></html>")

    async def fn(sess):
        await sess.context.route("**/*", gone)
        await ensure_login(sess, s, _N())
    with pytest.raises(ChallengeRequired, match="login form not found.*snapshot was saved"):
        asyncio.run(_run_plain(s, prof, fn))
    assert list((tmp_path / "debug").glob("linkedin-login-*.png")) and list((tmp_path / "debug").glob("linkedin-login-*.html"))


async def _run_plain(s, prof, fn):
    async with LinkedInSession(s, prof) as sess:
        return await fn(sess)


def test_missing_linkedin_credentials_are_a_clear_config_error(tmp_path):
    s, prof = make(tmp_path)
    (Path(prof.folder) / ".env").write_text("NAUKRI_EMAIL=a@b.com\nNAUKRI_PASSWORD=x\n")  # a Naukri login alone is not a LinkedIn login
    with pytest.raises(ConfigError, match="LinkedIn login"):
        s.linkedin_credentials(prof)


def test_linkedin_cookies_are_kept_apart_from_naukri(tmp_path):
    s, prof = make(tmp_path)
    assert s.linkedin_session_path(prof).name == "linkedin_state.json" and s.session_dir(prof) / "state.json" != s.linkedin_session_path(prof)
    assert url_is_logged_out("https://www.linkedin.com/checkpoint/challenge/") and not url_is_logged_out("https://www.linkedin.com/feed/")


def test_http_999_is_a_block_not_a_retry(tmp_path):
    s, prof = make(tmp_path)

    async def fn(sess):
        async def h(route):
            await route.fulfill(status=999, body="blocked")
        await sess.context.route("**/blocked", h)
        from app.linkedin.session import li_goto
        await li_goto(sess.page, "https://www.linkedin.com/blocked", s.browser)

    async def go():
        async with LinkedInSession(s, prof) as sess:
            await fn(sess)
    with pytest.raises(BlockedError):
        asyncio.run(go())


# ------------------------------------------------------------------------------------------------ search -> queue
def test_search_queues_relevant_jobs_and_skips_the_rest(tmp_path, data, repo):
    s, prof = make(tmp_path)
    runner = LinkedInRunner(s, repo, Matcher(None, ""), QAAgent(QACfg(use_llm=False), repo, None), _N())
    mock = LinkedInMock(logged_in=True)
    summary = asyncio.run(with_session(s, prof, mock, lambda sess: runner.search(sess, prof, data)))
    assert "linkedin search" in summary
    rows = {r["job_id"]: r for r in repo.list_jobs("me", limit=50)}
    assert rows["li:1001"]["status"] == m.QUEUED and rows["li:1002"]["status"] == m.QUEUED and rows["li:1003"]["status"] == m.QUEUED
    assert rows["li:1004"]["status"] == m.SKIPPED and "already applied" in rows["li:1004"]["reason"]
    assert rows["li:1005"]["status"] == m.SKIPPED and rows["li:1005"]["reason"].startswith("score")  # a pastry chef is not this user's field
    assert all(r["platform"] == "linkedin" for r in rows.values())
    assert mock.last_search["keywords"] == ["Python Developer"] and mock.last_search["location"] == ["Bengaluru"]
    assert mock.last_search["geoId"] == ["105214831"]  # the place id LinkedIn's lookup gave for "Bengaluru": the new interface ignores the bare text
    assert repo.count_queued("me", "naukri") == 0 and repo.count_queued("me", "linkedin") >= 3  # never mixed with Naukri's queue


def test_search_respects_the_users_apply_path_switches(tmp_path, data, repo):
    s, prof = make(tmp_path, li_easy_apply=False)
    runner = LinkedInRunner(s, repo, Matcher(None, ""), QAAgent(QACfg(use_llm=False), repo, None), _N())
    asyncio.run(with_session(s, prof, LinkedInMock(logged_in=True), lambda sess: runner.search(sess, prof, data)))
    row = next(r for r in repo.list_jobs("me") if r["job_id"] == "li:1001")
    assert row["status"] == m.SKIPPED and "Easy Apply is switched off" in row["reason"]


# ------------------------------------------------------------------------------------------------ Easy Apply
def easy_parts(s, repo, cfg=None):
    qa = QAAgent(QACfg(use_llm=False, unanswerable_policy="use_default"), repo, None)  # even with 'use_default', LinkedIn never guesses
    ext = ExternalApplier(s.browser, qa, _N(), headless=True)
    ext.configure(False, 2, 15, s.profiles[0].folder)
    return qa, ext, EasyApplier(s.browser, qa, ext, proof_dir=Path(s.storage.data_dir) / 'proof')


def run_apply(s, prof, mock, engine_name, repo, job_id: str, data):
    qa, ext, easy = easy_parts(s, repo)
    engine = easy if engine_name == "easy" else ExternalHandoff(s.browser, ext, proof_dir=Path(s.storage.data_dir) / 'proof')
    j = JOBS[job_id]
    job = JobPosting(job_id=f"li:{job_id}", url=f"https://www.linkedin.com/jobs/view/{job_id}/", title=j["title"], company=j["company"], platform="linkedin",
                     raw_url=f"https://www.linkedin.com/jobs/search/?keywords=x&currentJobId={job_id}",
                     apply_type="easy_apply" if engine_name == "easy" else "external")

    async def fn(sess):
        res = await engine.apply(sess.page, job, data, "me", prof.resume_path)
        flags = {}
        for k in ("__sent", "__discarded", "__follow"):
            try:
                flags[k] = await sess.page.evaluate(f"window.{k} || false")
            except Exception:  # noqa: BLE001
                flags[k] = None
        return res, flags
    return asyncio.run(with_session(s, prof, mock, fn)), job


def test_easy_apply_fills_every_step_from_the_users_data_and_verifies_the_confirmation(tmp_path, data, repo):
    s, prof = make(tmp_path)
    (res, flags), _ = run_apply(s, prof, LinkedInMock(logged_in=True), "easy", repo, "1001", data)
    assert res.status == m.APPLIED, res.reason
    answers = {r["question"]: r["answer"] for r in repo.list_qa("me")}
    assert answers["How many years of work experience do you have with Python?"] == "5"  # the user's own years, not a guess
    assert answers["Are you legally authorized to work in India?"] == "Yes"
    assert repo.count_pending() == 0


def test_unanswerable_required_question_discards_the_draft_and_asks_the_user(tmp_path, data, repo):
    s, prof = make(tmp_path)
    (res, flags), job = run_apply(s, prof, LinkedInMock(logged_in=True), "easy", repo, "1006", data)
    assert res.status == m.NEEDS_INPUT and "pilot license" in res.reason
    assert flags["__sent"] is False and flags["__discarded"] is True  # nothing was submitted, and no half-finished draft is left on LinkedIn
    q = repo.list_pending("me")[0]
    assert q["question"] == "Do you hold a valid pilot license?" and q["options"] == ["Yes", "No"] and q["job_id"] == "li:1006" and q["platform"] == "linkedin"


def test_after_the_user_answers_the_same_job_is_applied(tmp_path, data, repo):
    s, prof = make(tmp_path)
    run_apply(s, prof, LinkedInMock(logged_in=True), "easy", repo, "1006", data)
    q = repo.list_pending("me")[0]
    repo.resolve_pending(q["id"], "answered", "No", "job")  # what POST /questions/{id}/answer does
    (res, flags), _ = run_apply(s, prof, LinkedInMock(logged_in=True), "easy", repo, "1006", data)
    assert res.status == m.APPLIED, res.reason
    assert flags["__sent"] is True
    pilot = [r["answer"] for r in repo.list_qa("me") if "pilot" in r["question"]]
    assert pilot[0] == "No" and pilot[-1] is None  # newest first: the answer the user gave, after the first attempt that asked


def test_easy_apply_never_follows_the_company(tmp_path, data, repo):
    """LinkedIn pre-ticks 'Follow <company>'. It is a change to the user's account they did not ask for, so it is unticked before submit."""
    s, prof = make(tmp_path)
    (res, flags), _ = run_apply(s, prof, LinkedInMock(logged_in=True), "easy", repo, "1001", data)
    assert res.status == m.APPLIED and flags["__sent"] is True
    assert flags["__follow"] is False


# ------------------------------------------------------------------------------------------------ external hand-off
def test_external_job_opens_the_employer_site_and_fills_the_form_from_profile_data(tmp_path, data, repo):
    s, prof = make(tmp_path)
    mock = LinkedInMock(logged_in=True)
    (res, _), job = run_apply(s, prof, mock, "external", repo, "1002", data)
    assert res.status == m.APPLIED, res.reason
    assert "careers.acme.example/jobs/1002/apply" in res.reason and job.external_url.endswith("/jobs/1002/apply")
    assert "careers.acme.example/jobs/1002/apply" in mock.requests


def test_external_job_behind_the_leaving_linkedin_interstitial(tmp_path, data, repo):
    s, prof = make(tmp_path)
    mock = LinkedInMock(logged_in=True)
    (res, _), job = run_apply(s, prof, mock, "external", repo, "1003", data)
    assert res.status == m.APPLIED, res.reason
    assert job.external_url.startswith("https://careers.acme.example")
    assert "www.linkedin.com/safety/go/" in mock.requests  # it really went through the "leaving LinkedIn" page first


def test_external_form_with_a_question_the_data_cannot_answer_goes_to_the_inbox(tmp_path, data, repo):
    s, prof = make(tmp_path)
    (res, _), _ = run_apply(s, prof, LinkedInMock(logged_in=True), "external", repo, "1007", data)
    assert res.status == m.NEEDS_INPUT, res.reason
    q = repo.list_pending("me")[0]
    assert "flying aircraft" in q["question"] and q["job_id"] == "li:1007"


def test_external_apply_closes_extra_tabs(tmp_path, data, repo):
    s, prof = make(tmp_path)
    qa, ext, _ = easy_parts(s, repo)
    handoff = ExternalHandoff(s.browser, ext)
    job = JobPosting(job_id="li:1002", url="https://www.linkedin.com/jobs/view/1002/", title="x", company="y", platform="linkedin")

    async def fn(sess):
        await handoff.apply(sess.page, job, data, "me", prof.resume_path)
        return len(sess.context.pages)
    assert asyncio.run(with_session(s, prof, LinkedInMock(logged_in=True), fn)) == 1


# ------------------------------------------------------------------------------------------------ whole cycle
def test_full_cycle_search_then_apply_records_everything(tmp_path, data, repo):
    s, prof = make(tmp_path, li_max_applications_per_run=0)  # 0 = no per-run limit
    notifier = _N()
    runner = LinkedInRunner(s, repo, Matcher(None, ""), QAAgent(QACfg(use_llm=False), repo, None), notifier)

    async def fn(sess):
        found = await runner.search(sess, prof, data)
        applied, summary = await runner.apply(sess, prof, data)
        return found, applied, summary
    found, applied, summary = asyncio.run(with_session(s, prof, LinkedInMock(logged_in=True), fn))
    rows = {r["job_id"]: r["status"] for r in repo.list_jobs("me", limit=50)}
    # 1001 easy, 1002 + 1003 external, 1006 (pilot question) and 1007 (essay) need the user
    assert rows["li:1001"] == m.APPLIED and rows["li:1002"] == m.APPLIED and rows["li:1003"] == m.APPLIED
    assert rows["li:1006"] == m.NEEDS_INPUT and rows["li:1007"] == m.NEEDS_INPUT
    assert rows["li:1008"] == m.NEEDS_REVIEW  # a required cover-letter file the user has not provided
    assert applied == 3 and "3 applied" in summary  # the per-run cap (5) was not reached: everything that could be applied was
    assert repo.count_applied_today("me", "linkedin") == 3 and repo.count_applied_today("me", "naukri") == 0
    assert repo.count_pending("me") == 2 and repo.profile_stats("me")["needs_input"] == 2
    assert any("LinkedIn" in str(n) for n in notifier.sent)


def test_the_per_run_cap_is_respected(tmp_path, data, repo):
    s, prof = make(tmp_path, li_max_applications_per_run=1)
    runner = LinkedInRunner(s, repo, Matcher(None, ""), QAAgent(QACfg(use_llm=False), repo, None), _N())

    async def fn(sess):
        await runner.search(sess, prof, data)
        return await runner.apply(sess, prof, data)
    applied, _ = asyncio.run(with_session(s, prof, LinkedInMock(logged_in=True), fn))
    assert applied == 1 and repo.count_applied_today("me", "linkedin") == 1


# ------------------------------------------------------------------------------------------------ agent: a LinkedIn problem never hurts Naukri
class _FakeSession:
    def __init__(self, exc: Exception | None) -> None:
        self.exc = exc

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return None


def _agent(tmp_path, repo):
    from app.agent import Agent
    s, prof = make(tmp_path)
    return Agent(s, repo, _N(), None), prof, s


def test_linkedin_trouble_inside_a_combined_run_trips_only_the_linkedin_breaker(tmp_path, data, repo, monkeypatch):
    agent, prof, s = _agent(tmp_path, repo)

    async def boom(*a, **k):
        raise ChallengeRequired("LinkedIn security check")
    monkeypatch.setattr("app.agent.LinkedInSession", lambda *a, **k: _FakeSession(None))
    monkeypatch.setattr("app.agent.li_login", boom)
    out = asyncio.run(agent._linkedin_cycle(prof, data, own_breaker=True))
    assert "ChallengeRequired" in out and "security check" in out  # reported, not raised: the Naukri half of the run carries on
    assert int(repo.kv_get(agent.breaker_for("me:linkedin")._p + "failures", "0")) == 1  # LinkedIn's own breaker counted it
    assert int(repo.kv_get(agent.breaker_for("me")._p + "failures", "0") or 0) == 0  # the Naukri breaker is untouched


def test_linkedin_only_run_raises_so_the_run_shows_as_failed(tmp_path, data, repo, monkeypatch):
    agent, prof, s = _agent(tmp_path, repo)

    async def boom(*a, **k):
        raise BlockedError("HTTP 999")
    monkeypatch.setattr("app.agent.LinkedInSession", lambda *a, **k: _FakeSession(None))
    monkeypatch.setattr("app.agent.li_login", boom)
    with pytest.raises(BlockedError):
        asyncio.run(agent._linkedin_cycle(prof, data, own_breaker=False))
    out = asyncio.run(agent.run("linkedin", "me"))  # through the public entry point: reported as a failed run
    assert out.ok is False and "999" in out.detail
    assert agent.breaker_for("me:linkedin").is_open()  # HTTP 999 is a suspected block: LinkedIn pauses, Naukri does not
    assert not agent.breaker_for("me").is_open()


def test_linkedin_switched_off_is_a_clear_message(tmp_path, data, repo):
    agent, prof, s = _agent(tmp_path, repo)
    prof.search["li_enabled"] = False
    assert asyncio.run(agent._linkedin_cycle(prof, data, own_breaker=True)) == "linkedin: off for this user"
    with pytest.raises(ConfigError, match="switched off"):
        asyncio.run(agent._linkedin_cycle(prof, data, own_breaker=False))


# ------------------------------------------------------------------------------------------------ opt-ins and exclusions
def test_account_creation_on_employer_sites_is_off_unless_the_user_opts_in():
    assert SearchCfg().li_create_accounts is False and SearchCfg().li_skip_sites == []


def test_a_required_cover_letter_is_never_replaced_by_the_resume(tmp_path, data, repo):
    s, prof = make(tmp_path)
    (res, _), _ = run_apply(s, prof, LinkedInMock(logged_in=True), "external", repo, "1008", data)
    assert res.status == m.NEEDS_REVIEW and "cover letter" in res.reason.lower() and "cover_letter.pdf" in res.reason
    assert repo.count_pending() == 0  # a file cannot be typed into the inbox: the user is told where to put it


def test_the_users_own_cover_letter_file_is_used_when_present(tmp_path, data, repo):
    s, prof = make(tmp_path)
    (Path(prof.folder) / "cover_letter.pdf").write_bytes(b"%PDF-1.3 my own letter")
    (res, _), _ = run_apply(s, prof, LinkedInMock(logged_in=True), "external", repo, "1008", data)
    assert res.status == m.APPLIED, res.reason


@pytest.mark.parametrize("skip", ["acme.example", "ACME.EXAMPLE", "careers.acme"])
def test_sites_the_user_excluded_are_not_touched(tmp_path, data, repo, skip):
    s, prof = make(tmp_path)
    qa, ext, _ = easy_parts(s, repo)
    job = JobPosting(job_id="li:1002", url="https://www.linkedin.com/jobs/view/1002/", title="x", company="y", platform="linkedin")
    mock = LinkedInMock(logged_in=True)

    async def fn(sess):
        return await ExternalHandoff(s.browser, ext, [skip]).apply(sess.page, job, data, "me", prof.resume_path)
    res = asyncio.run(with_session(s, prof, mock, fn))
    assert res.status == m.SKIPPED and "skipped by your settings" in res.reason
    assert not any(r.startswith("careers.acme.example") and r.endswith("/apply") and "form" in r for r in mock.requests)  # nothing was submitted
    assert repo.count_applied_today("me") == 0


# ------------------------------------------------------------------------------------------------ parallel users
def test_two_users_run_linkedin_in_parallel_without_touching_each_other(tmp_path, data, repo):
    """Two real browsers at once: separate cookie files, separate queues, separate inboxes, counters that do not leak."""
    s, a = make(tmp_path, li_max_applications_per_run=0)
    folder_b = tmp_path / "other"
    folder_b.mkdir()
    (folder_b / ".env").write_text("LINKEDIN_EMAIL=b@x.com\nLINKEDIN_PASSWORD=pw\n")
    b = ProfileCfg(name="other", folder=str(folder_b), resume_path=a.resume_path, search=dict(a.search))
    s.profiles = [a, b]
    runner = LinkedInRunner(s, repo, Matcher(None, ""), QAAgent(QACfg(use_llm=False), repo, None), _N())
    seen_concurrently = {"max": 0, "now": 0}

    async def one(prof):
        async with LinkedInSession(s, prof) as sess:
            await sess.context.route("**/*", LinkedInMock(logged_in=True).handler)
            seen_concurrently["now"] += 1
            seen_concurrently["max"] = max(seen_concurrently["max"], seen_concurrently["now"])
            try:
                await runner.search(sess, prof, data)
                return await runner.apply(sess, prof, data)
            finally:
                seen_concurrently["now"] -= 1
                await sess.save_state()

    async def both():
        return await asyncio.gather(one(a), one(b))
    (applied_a, _), (applied_b, _) = asyncio.run(both())
    assert seen_concurrently["max"] == 2  # genuinely overlapping
    assert applied_a == 3 and applied_b == 3
    assert repo.count_applied_today("me", "linkedin") == 3 and repo.count_applied_today("other", "linkedin") == 3
    assert {q["profile"] for q in repo.list_pending()} == {"me", "other"} and repo.count_pending("me") == 2 and repo.count_pending("other") == 2
    assert s.linkedin_session_path(a).exists() and s.linkedin_session_path(b).exists() and s.linkedin_session_path(a) != s.linkedin_session_path(b)
    # the same job id exists for both users: one user's row never blocks the other's
    assert repo.job_exists("me", "li:1001") and repo.job_exists("other", "li:1001")


# ------------------------------------------------------------------------------------------------ places + external link
def test_the_search_is_pinned_to_the_users_city_with_linkedins_own_place_id(tmp_path, data, repo):
    """Regression: the new interface ignored location=Hyderabad and showed United States jobs (the account's default place)."""
    s, prof = make(tmp_path, locations=["Bengaluru", "Hyderabad"])
    runner = LinkedInRunner(s, repo, Matcher(None, ""), QAAgent(QACfg(use_llm=False), repo, None), _N())
    mock = LinkedInMock(logged_in=True)
    asyncio.run(with_session(s, prof, mock, lambda sess: runner.search(sess, prof, data)))
    assert sorted(set(mock.geo_lookups)) == ["Bengaluru", "Hyderabad"]  # one lookup per place, not per page
    assert repo.kv_get("li_geo:hyderabad") == "105556991" and repo.kv_get("li_geo:bengaluru") == "105214831"  # remembered across runs

    again = LinkedInMock(logged_in=True)  # a later run: no lookups at all, the ids come from the database
    runner2 = LinkedInRunner(s, repo, Matcher(None, ""), QAAgent(QACfg(use_llm=False), repo, None), _N())
    asyncio.run(with_session(s, prof, again, lambda sess: runner2.search(sess, prof, data)))
    assert again.geo_lookups == []


def test_when_the_place_lookup_fails_the_search_still_runs_with_the_plain_text(tmp_path, data, repo, monkeypatch):
    real_sleep = asyncio.sleep

    async def fast(*a, **k):  # still yields to the event loop (a sleep that never yields would starve Playwright's polling)
        await real_sleep(0)
    monkeypatch.setattr("app.linkedin.job_search.asyncio.sleep", fast)
    s, prof = make(tmp_path)
    runner = LinkedInRunner(s, repo, Matcher(None, ""), QAAgent(QACfg(use_llm=False), repo, None), _N())
    mock = LinkedInMock(logged_in=True)
    mock.geo_fail = True  # LinkedIn answers bursts with an HTML page instead of JSON
    asyncio.run(with_session(s, prof, mock, lambda sess: runner.search(sess, prof, data)))
    assert "geoId" not in mock.last_search and mock.last_search["location"] == ["Bengaluru"]
    assert repo.kv_get("li_geo:bengaluru") is None  # a failure is never remembered


def test_search_url_carries_geo_id_and_text():
    cfg = SearchCfg()
    from app.config import ProfileData
    d = ProfileData(name="x", total_experience_years=3)
    u = build_search_url("Designer", "Pune", cfg, d, geo_id="110308773")
    assert "geoId=110308773" in u and "location=Pune" in u and "geoId" not in build_search_url("Designer", "Pune", cfg, d)


def test_the_employer_url_is_taken_from_linkedins_safety_link_and_nothing_else():
    dest = "https://ats.rippling.com/widewail/jobs/24d5f315?jobSite=Linked"
    link = "https://www.linkedin.com/safety/go/?url=" + __import__("urllib.parse", fromlist=["quote"]).quote(dest, safe="")
    assert ExternalHandoff.destination_of(link) == dest
    for bad in ("https://evil.example/safety/go/?url=https%3A%2F%2Fphish.example", "https://www.linkedin.com/jobs/view/1/", "", "/safety/go/?url=x"):
        assert ExternalHandoff.destination_of(bad) == ""


def test_a_link_style_apply_goes_straight_to_the_employer_but_a_button_goes_through_the_interstitial(tmp_path, data, repo):
    s, prof = make(tmp_path)
    link_mock, button_mock = LinkedInMock(logged_in=True), LinkedInMock(logged_in=True)
    (res_a, _), _ = run_apply(s, prof, link_mock, "external", repo, "1002", data)
    (res_b, _), _ = run_apply(s, prof, button_mock, "external", repo, "1003", data)
    assert res_a.status == m.APPLIED and res_b.status == m.APPLIED
    assert "www.linkedin.com/safety/go/" not in link_mock.requests  # the <a href> carried the employer URL: no detour through LinkedIn
    assert "www.linkedin.com/safety/go/" in button_mock.requests  # a <button> has no href: clicked, then "Continue" on the leaving page


def test_debug_snapshots_are_capped_so_a_loop_cannot_fill_the_disk(tmp_path):
    import os
    from app.linkedin import session as sess_mod
    d = tmp_path / "dbg"
    d.mkdir()
    for n in range(30):
        for ext in (".png", ".html"):
            f = d / f"linkedin-no-cards-{1000 + n}{ext}"
            f.write_bytes(b"x")
            os.utime(f, (1000 + n, 1000 + n))
    (d / "keep-me.txt").write_text("not a LinkedIn snapshot")
    sess_mod._prune_debug(d)
    left = sorted(p.name for p in d.glob("linkedin-*.html"))
    assert len(left) == sess_mod.KEEP_SNAPSHOTS and left[-1] == "linkedin-no-cards-1029.html" and (d / "keep-me.txt").exists()
    assert len(list(d.glob("linkedin-*.png"))) == sess_mod.KEEP_SNAPSHOTS


# ------------------------------------------------------------------------------------------------ proof of application
def test_a_successful_external_application_leaves_a_screenshot_and_the_confirmation_text(tmp_path, data, repo):
    s, prof = make(tmp_path)
    (res, _), job = run_apply(s, prof, LinkedInMock(logged_in=True), "external", repo, "1002", data)
    assert res.status == m.APPLIED
    assert 'confirmation: "' in res.reason and "Thank you for applying" in res.reason
    shot = Path(res.reason.split("screenshot: ")[1].strip())
    assert shot.exists() and shot.suffix == ".png" and shot.stat().st_size > 500 and shot.parent.name == "proof"


def test_a_successful_easy_apply_leaves_a_screenshot_of_linkedins_confirmation(tmp_path, data, repo):
    s, prof = make(tmp_path)
    (res, _), _ = run_apply(s, prof, LinkedInMock(logged_in=True), "easy", repo, "1001", data)
    assert res.status == m.APPLIED and "screenshot: " in res.reason
    assert Path(res.reason.split("screenshot: ")[1].strip()).exists()


def test_a_failed_or_parked_application_leaves_no_proof(tmp_path, data, repo):
    s, prof = make(tmp_path)
    (res, _), _ = run_apply(s, prof, LinkedInMock(logged_in=True), "external", repo, "1007", data)
    assert res.status == m.NEEDS_INPUT and "screenshot" not in res.reason


# ------------------------------------------------------------------------------------------------ search -> apply interleaved
def _runner(s, repo, notifier=None):
    return LinkedInRunner(s, repo, Matcher(None, ""), QAAgent(QACfg(use_llm=False), repo, None), notifier or _N())


def test_applying_starts_after_the_first_search_not_after_every_search(tmp_path, data, repo):
    """With 13 titles x 4 cities the old flow opened 100+ result pages before the first application."""
    s, prof = make(tmp_path, keywords=["Python Developer", "Python Engineer", "Backend Python"], li_titles_per_run=3, li_max_applications_per_run=0)
    runner, mock = _runner(s, repo), LinkedInMock(logged_in=True)
    applied, summary = asyncio.run(with_session(s, prof, mock, lambda sess: runner.cycle(sess, prof, data)))
    searches = [i for i, e in enumerate(mock.events) if e == "list"]
    first_employer = mock.events.index("employer")
    assert len(searches) == 3 and searches[0] < first_employer < searches[-1]  # the first application happened between searches
    assert applied == 3 and repo.count_applied_today("me", "linkedin") == 3 and "3 applied" in summary


def test_page_two_is_only_read_when_page_one_was_full(tmp_path, data, repo):
    s, prof = make(tmp_path, keywords=["Python Developer", "Python Engineer"], li_titles_per_run=2, li_max_applications_per_run=1, li_pages=2)
    runner, mock = _runner(s, repo), LinkedInMock(logged_in=True)
    asyncio.run(with_session(s, prof, mock, lambda sess: runner.cycle(sess, prof, data)))
    assert mock.events.count("list") <= 2  # 8 cards per page (< 20): never a second page for the same title


def test_titles_rotate_across_runs_so_every_title_gets_its_turn(tmp_path, data, repo):
    s, prof = make(tmp_path, keywords=["A one", "B two", "C three", "D four", "E five"], li_titles_per_run=2)
    runner = _runner(s, repo)
    cfg = lambda: s.effective_search(prof)  # noqa: E731
    seen = [runner.titles_for_this_run(prof, cfg(), data)[0] for _ in range(3)]
    assert seen == [["A one", "B two"], ["C three", "D four"], ["E five", "A one"]]
    s2, prof2 = make(tmp_path, keywords=["A one", "B two"], li_titles_per_run=4)
    assert _runner(s2, repo).titles_for_this_run(prof2, s2.effective_search(prof2), data)[0] == ["A one", "B two"]  # few titles: all of them, every run


def test_junk_titles_copied_from_listings_never_become_searches(tmp_path, data, repo):
    s, prof = make(tmp_path, keywords=["Walk-in || Face To Face Interview | Java Developer | 9 Jan", "Java Backend Developer | Spring Boot", "URGENT hiring Java dev", "Java Developer"])
    titles, _ = _runner(s, repo).titles_for_this_run(prof, s.effective_search(prof), data)
    assert titles == ["Java Backend Developer", "Java Developer"]


def test_the_per_run_cap_stops_the_search_early(tmp_path, data, repo):
    s, prof = make(tmp_path, keywords=["Python Developer", "Python Engineer", "Backend Python"], li_titles_per_run=3, li_max_applications_per_run=1)
    runner, mock = _runner(s, repo), LinkedInMock(logged_in=True)
    applied, _ = asyncio.run(with_session(s, prof, mock, lambda sess: runner.cycle(sess, prof, data)))
    assert applied == 1 and mock.events.count("list") == 1  # cap reached after the first batch: no more searching


# ------------------------------------------------------------------------------------------------ regressions from the first real runs
def test_location_matching_understands_how_job_sites_write_places():
    from app.ai.matcher import _canon_loc, location_matches
    wanted = {_canon_loc(x) for x in ["Hyderabad", "Bengaluru", "Pune", "Chennai"]}
    for ok in ("Hyderabad (On-site)", "Chennai (Hybrid)", "Greater Bengaluru Area (On-site)", "Pune City (On-site)", "Pune District (Hybrid)",
               "Bengaluru East (Hybrid)", "Bangalore, Karnataka, India", "Hyderabad, Telangana, India", "Pune Division (On-site)"):
        assert location_matches(ok, wanted), ok  # all of these were wrongly rejected as 'location mismatch'
    for bad in ("Mumbai (Hybrid)", "United States (Remote)", "CS FOR ALL", "Secunderabad", "Punekar Road"):
        assert not location_matches(bad, wanted), bad


def test_a_job_opens_inside_the_search_it_came_from_not_on_the_bare_job_id_page(tmp_path, data, repo):
    """Regression: '?currentJobId=<id>' alone shows LinkedIn's Jobs home banner ('Search for more than just job titles'), so every job looked
    like it had no Apply button and its title was the banner text."""
    s, prof = make(tmp_path)
    mock = LinkedInMock(logged_in=True)

    async def fn(sess):
        cards = await LinkedInSearcher(s.browser, repo).fetch_batch(sess.page, s.effective_search(prof), data, "Python Developer", "Bengaluru", 1)
        return cards
    cards = asyncio.run(with_session(s, prof, mock, fn))
    assert cards and all("currentJobId=" in c.raw_url and "keywords=Python+Developer" in c.raw_url and "geoId=105214831" in c.raw_url for c in cards)
    assert job_page_url(cards[0]) == cards[0].raw_url
    old = JobPosting(job_id="li:1001", url="u", title="Python Developer")  # saved before raw_url existed
    assert "currentJobId=1001" in job_page_url(old) and "keywords=Python+Developer" in job_page_url(old)


def test_a_page_that_is_not_a_job_pane_is_not_recorded_as_a_skipped_job(tmp_path, data, repo):
    """A page we could not read must be retried next time, never stored as 'no apply button' forever."""
    s, prof = make(tmp_path)
    searcher = LinkedInSearcher(s.browser, repo)
    job = JobPosting(job_id="li:1001", url="u", title="Python Developer", platform="linkedin", raw_url="https://www.linkedin.com/jobs/search-results/?currentJobId=1001")

    async def fn(sess):
        return await searcher.enrich(sess.page, job)  # the bare form: the mock serves the Jobs home banner
    with pytest.raises(AgentError, match="not recognised"):
        asyncio.run(with_session(s, prof, LinkedInMock(logged_in=True), fn))
    assert job.title == "Python Developer" and job.apply_type == ""  # the banner text never leaked into the job
    runner = _runner(s, repo)

    async def go(sess):
        return await runner._evaluate(sess.page, prof, data, s.effective_search(prof), s.effective_search(prof), [job])
    asyncio.run(with_session(s, prof, LinkedInMock(logged_in=True), go))
    assert not repo.job_exists("me", "li:1001")  # not stored: it will be read again next run


def test_closing_a_browser_that_is_already_gone_does_not_fail_the_run(tmp_path):
    """Regression: 'BrowserContext.close: Connection closed while reading from the driver' turned a closed window into a failed run."""
    s, prof = make(tmp_path)

    async def go():
        async with LinkedInSession(s, prof) as sess:
            await sess.browser.close()  # the user closes the window / the browser crashes
        return "left cleanly"
    assert asyncio.run(go()) == "left cleanly"


def test_http_429_is_a_short_pause_not_six_hours(tmp_path):
    from app.config import SafetyCfg
    from app.db.repository import Repository
    from app.errors import BlockedError, RateLimited
    from app.safety import CircuitBreaker
    e = RateLimited("429")
    assert isinstance(e, BlockedError) and e.cooldown_hours == 0.5
    repo = Repository(str(tmp_path / "t.db"))
    br = CircuitBreaker(repo, SafetyCfg(), scope="u:linkedin")
    assert br.record_failure("429", severe=True, cooldown_hours=e.cooldown_hours)
    assert 0.4 < br.remaining_hours() <= 0.5
    br.reset()
    br.record_failure("403", severe=True)
    assert br.remaining_hours() > 5


def test_a_guest_page_is_not_a_login(tmp_path):
    """LinkedIn serves public /jobs and /feed pages to guests: without the li_at session cookie the user is NOT logged in."""
    from app.linkedin.session import has_session_cookie

    s, prof = make(tmp_path)

    async def fn(sess):
        await sess.page.goto("https://www.linkedin.com/feed/")
        return await has_session_cookie(sess.page)
    assert asyncio.run(with_session(s, prof, LinkedInMock(logged_in=False), fn)) is False
    assert asyncio.run(with_session(s, prof, LinkedInMock(logged_in=True), fn)) is True


def test_a_company_site_timeout_fails_that_job_not_the_run(tmp_path, data, repo, monkeypatch):
    s, prof = make(tmp_path, li_max_applications_per_run=0)
    runner = LinkedInRunner(s, repo, Matcher(None, ""), QAAgent(QACfg(use_llm=False), repo, None), _N())
    real = ExternalHandoff.apply

    async def flaky(self, page, job, *a, **k):
        if job.job_id == "li:1002":
            raise RuntimeError("Page.goto: net::ERR_TIMED_OUT at https://careers.example.com/x Call log: - navigating")
        return await real(self, page, job, *a, **k)
    monkeypatch.setattr(ExternalHandoff, "apply", flaky)

    async def fn(sess):
        await runner.search(sess, prof, data)
        return await runner.apply(sess, prof, data)
    applied, _ = asyncio.run(with_session(s, prof, LinkedInMock(logged_in=True), fn))
    rows = {r["job_id"]: r for r in repo.list_jobs("me", limit=50)}
    assert rows["li:1002"]["status"] == m.FAILED and "company site problem" in rows["li:1002"]["reason"]
    assert rows["li:1001"]["status"] == m.APPLIED and rows["li:1003"]["status"] == m.APPLIED and applied >= 2


def test_linkedin_profile_refresh_toggles_only_the_headline_period(tmp_path):
    from app.linkedin.profile_refresh import refresh_headline, toggled
    assert toggled("Java Developer") == "Java Developer." and toggled("Java Developer.") == "Java Developer"
    s, prof = make(tmp_path)
    mock = LinkedInMock(logged_in=True)
    res = asyncio.run(with_session(s, prof, mock, lambda sess: refresh_headline(sess.page, s.browser)))
    assert res == "done" and mock.saved_headline == "Java Developer at Acme."  # same words, one period added
    assert mock.events.count("profile-save") == 1


def test_the_profile_edit_guard_refuses_everything_but_edit_intro_and_save(tmp_path):
    from app.linkedin.guard import ForbiddenAction, li_edit_click
    s, prof = make(tmp_path)

    async def fn(sess):
        await sess.page.goto("https://www.linkedin.com/in/me/")
        with pytest.raises(ForbiddenAction):
            await li_edit_click(s.browser, sess.page.get_by_label("Edit profile photo"))
        await li_edit_click(s.browser, sess.page.get_by_label("Edit intro"))
    asyncio.run(with_session(s, prof, LinkedInMock(logged_in=True), fn))


def test_unusual_activity_in_a_job_description_is_not_a_restriction_but_a_notice_heading_is(tmp_path):
    from app.errors import BlockedError
    from app.linkedin.session import li_goto
    s, prof = make(tmp_path)
    pages = {"/jobs/view/1": "<html><body><h2>About the job</h2><p>You will detect unusual activity and accounts temporarily restricted for fraud.</p></body></html>",
             "/notice": "<html><body><h1>We've detected unusual activity on your account</h1></body></html>"}

    async def fn(sess):
        async def serve(route):
            await route.fulfill(status=200, content_type="text/html", body=pages.get(route.request.url.split("linkedin.com")[-1].split("?")[0], "<html></html>"))
        await sess.context.route("**/*", serve)
        await li_goto(sess.page, "https://www.linkedin.com/jobs/view/1", s.browser)  # fine
        with pytest.raises(BlockedError):
            await li_goto(sess.page, "https://www.linkedin.com/notice", s.browser)
    asyncio.run(with_session(s, prof, LinkedInMock(logged_in=True), fn))
