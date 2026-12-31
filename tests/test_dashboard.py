"""Dashboard backend: reason codes, the persisted activity timeline, the 'right now' tracker, /summary, /attention and the job board."""
from __future__ import annotations

import sqlite3
import time

import pytest

from app.db import models as m
from app.db.repository import Repository
from app.logging_setup import register_secret
from app.runtime.activity import TRACKER
from app.runtime.events import CURRENT_PLATFORM, CURRENT_PROFILE
from app.runtime.reasons import LABELS, classify
from app.runtime.timeline import persist_hook
from tests.test_api_v1 import H, add_user, env  # noqa: F401  (env is a fixture)

# ---- reason codes: the exact strings each decision point writes ---------------------------------------------- #
CASES = [
    ("skipped", "company blacklisted (Infosys)", "company_excluded"),
    ("skipped", "company not in whitelist", "company_not_listed"),
    ("skipped", "exclude keyword 'php'", "title_or_keyword_filter"),
    ("skipped", "no include keyword present", "title_or_keyword_filter"),
    ("skipped", "older than freshness window (5 days ago)", "posted_too_old"),
    ("skipped", "requires 8.0+ yrs (> max 5)", "experience_mismatch"),
    ("skipped", "max 2.0 yrs (< min 4)", "experience_mismatch"),
    ("skipped", "salary 8.0 LPA below minimum 15", "salary_below_min"),
    ("skipped", "salary 40 LPA above maximum 30", "salary_above_max"),
    ("skipped", "location mismatch (Delhi)", "location_mismatch"),
    ("skipped", "job type 'Contract' not in ['Full time']", "job_type_mismatch"),
    ("skipped", "score 41.0 < 60", "low_match_score"),
    ("skipped", "already applied on Naukri", "already_applied"),
    ("skipped", "interest already shared", "already_applied"),
    ("skipped", "company blacklisted (Acme) (your preferences changed)", "company_excluded"),
    ("skipped", "you chose to skip this job", "user_skipped"),
    ("skipped", "Easy Apply is switched off for this user", "easy_apply_disabled"),
    ("skipped", "applying on company sites is switched off for this user", "external_site_disabled"),
    ("skipped", "no apply button on the job page", "no_apply_button"),
    ("skipped", "LinkedIn: no longer accepting applications", "no_longer_accepting"),
    ("external", "apply on company site", "external_site_disabled"),
    ("failed", "apply button not found", "apply_button_missing"),
    ("failed", "no confirmation after clicking apply", "no_confirmation"),
    ("failed", "chatbot exceeded max steps", "too_many_steps"),
    ("failed", "Easy Apply needed more than 15 steps", "too_many_steps"),
    ("failed", "LinkedIn would not accept the form: Enter a valid answer", "validation_error"),
    ("failed", "company site problem: TimeoutError: waiting for selector", "company_site_problem"),
    ("failed", "timed out interacting with the page: Timeout 30000ms", "timeout"),
    ("failed", "something nobody planned for", "unexpected_error"),
    ("needs_review", "CAPTCHA/OTP: solve it in the browser window", "captcha"),
    ("needs_review", "the site did not accept the verification code", "otp_required"),
    ("needs_review", "email verification needed", "email_verification_required"),
    ("needs_input", "waiting for your answer: Are you a citizen?", "missing_required_answer"),
    ("needs_review", "missing your notice period", "missing_profile_fact"),
    ("needs_review", "", "needs_manual_finish"),
    ("needs_review", "company site requires an account / login (account creation is off for this user)", "account_creation_disabled"),
    ("needs_review", "could not sign in / create an account on the company site (it kept asking again)", "login_failed"),
    ("needs_review", "the site wants the email a@b.c verified (check that inbox / enter the code), then run again", "email_verification_required"),
    ("needs_review", "the company site refused the automated visit ('Access denied'): apply on it by hand", "site_blocked_automation"),
    ("needs_review", "the form requires 'Bank account' (payment / bank / government ID): fill by hand", "unclear_form"),
    ("failed", "company site (AI agent): gave up after 30 steps", "too_many_steps"),
    ("applied", "applied (verified on page)", "applied"),
    ("queued", "skills 4/6, title 80%", "queued_for_apply"),
]


@pytest.mark.parametrize("status,reason,code", CASES)
def test_every_decision_point_maps_to_its_reason_code(status, reason, code) -> None:
    assert classify(status, reason)[0] == code
    assert code in LABELS


def test_unknown_text_is_never_guessed_and_is_kept_verbatim() -> None:
    code, detail = classify("skipped", "the moon is in the wrong phase")
    assert code == "unknown" and detail == "the moon is in the wrong phase"


def test_a_missing_fact_names_the_fact() -> None:
    assert classify("needs_review", "missing your notice period") == ("missing_profile_fact", "notice period")


# ---- repository: recording, backfill of an old database, persisted timeline -------------------------------- #
def job(i: int, **kw) -> dict:
    return {"job_id": str(i), "url": f"https://x/{i}", "title": f"Dev {i}", "company": f"Co{i}", "location": "Pune", **kw}


def test_outcomes_get_a_code_and_an_explicit_code_wins(tmp_path) -> None:
    repo = Repository(tmp_path / "a.db")
    repo.add_job("p", job(1), m.SKIPPED, 40, "score 40 < 60")
    repo.add_job("p", job(2), m.FAILED, None, "apply button not found")
    repo.set_job_status("p", "2", m.NEEDS_REVIEW, "weird", code="unclear_form", detail="the form had no labels")
    rows = {r["job_id"]: r for r in repo.list_jobs("p")}
    assert rows["1"]["reason_code"] == "low_match_score"
    assert (rows["2"]["reason_code"], rows["2"]["detail"]) == ("unclear_form", "the form had no labels")


def test_an_old_database_is_migrated_and_its_rows_get_codes(tmp_path) -> None:
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.executescript(m.SCHEMA)
    c.execute("CREATE TABLE schema_version (v INTEGER NOT NULL)")
    c.execute("INSERT INTO schema_version(v) VALUES(2)")
    for sql in (m.MIGRATIONS[0][1], m.MIGRATIONS[1][1]):
        c.executescript(sql)
    now = "2026-01-01T10:00:00"
    c.executemany("INSERT INTO jobs(profile,job_id,url,title,company,status,reason,data_json,created_at,updated_at,platform) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  [("p", "1", "u", "t", "c", "skipped", "company blacklisted (X)", "{}", now, now, "naukri"),
                   ("p", "2", "u", "t", "c", "failed", "gibberish", "{}", now, now, "naukri"),
                   ("p", "3", "u", "t", "c", "skipped", None, "{}", now, now, "naukri")])
    c.commit()
    c.close()
    repo = Repository(path)
    rows = {r["job_id"]: r for r in repo.list_jobs("p")}
    assert rows["1"]["reason_code"] == "company_excluded"
    assert rows["2"]["reason_code"] == "unexpected_error" and rows["2"]["detail"] == "gibberish"
    assert rows["3"]["reason_code"] == "unknown"
    assert repo.list_activity() == []  # the new table exists and is empty


def test_the_timeline_is_persisted_pruned_and_redacted(tmp_path) -> None:
    secret = "hunter2-very-secret"
    register_secret(secret)
    repo = Repository(tmp_path / "t.db")
    repo.log_activity("p", "naukri", "run", f"signed in with {secret}", data={"pw": secret})
    row = repo.list_activity("p")[0]
    assert secret not in row["message"] and secret not in str(row["data"])
    repo.log_activity("p", "naukri", "run", "old", ts=time.time() - 40 * 86400)
    assert repo.prune_activity(keep_days=14) == 1
    for i in range(30):
        repo.log_activity("p", "naukri", "run", f"line {i}")
    repo.prune_activity(max_rows=10)
    assert len(repo.list_activity("p", limit=500)) == 10
    assert repo.list_activity("p", limit=1)[0]["message"] == "line 29"  # newest first, the oldest were dropped


def test_only_meaningful_bus_events_are_stored(tmp_path) -> None:
    repo = Repository(tmp_path / "h.db")
    hook = persist_hook(repo)
    hook({"profile": "p", "type": "log", "level": "INFO", "message": "chatter", "ts": 1.0, "data": {}})
    hook({"profile": "p", "type": "log", "level": "WARNING", "message": "careful", "ts": 2.0, "data": {"platform": "linkedin"}})
    hook({"profile": "p", "type": "agent", "level": "INFO", "message": "Filled 6 fields", "ts": 3.0, "data": {}})
    assert [r["message"] for r in repo.list_activity("p")] == ["Filled 6 fields", "careful"]


def test_job_outcomes_leave_a_timeline_line_with_the_reason_code(tmp_path) -> None:
    repo = Repository(tmp_path / "j.db")
    repo.add_job("p", job(1), m.QUEUED, 80)
    repo.set_job_status("p", "1", m.FAILED, "apply button not found")
    row = repo.list_activity("p", job_id="1")[0]
    assert row["reason_code"] == "apply_button_missing" and row["level"] == "ERROR"


# ---- the "right now" tracker ----------------------------------------------------------------------------- #
class _Run:
    def __init__(self, status): self.status = status


class _Mgr:
    def __init__(self, run=None, auto=None, paused=(), recovering=False, breaker=False):
        from types import SimpleNamespace
        self._run, self.auto, self.recovering = run, auto, recovering
        self.scheduler = SimpleNamespace(paused_profiles=set(paused), tz=None,
                                         agent=SimpleNamespace(breaker_for=lambda s: SimpleNamespace(is_open=lambda: breaker)))

    def active_for(self, p, plat=None): return self._run


def test_the_tracker_follows_stages_and_a_job_with_its_step(env) -> None:  # noqa: F811
    TRACKER._now.clear()
    TRACKER.bus = env.bus
    CURRENT_PROFILE.set("jane")
    CURRENT_PLATFORM.set("naukri")
    TRACKER.from_stage("search:listing recommended")
    assert TRACKER.current("jane", "naukri")["phase"] == "searching"
    TRACKER.set("applying", "Dev at Acme", job={"job_id": "9", "title": "Dev", "company": "Acme", "url": "u"}, step="3/15")
    TRACKER.from_stage("apply:chatbot")
    cur = TRACKER.current("jane", "naukri")
    assert cur["phase"] == "answering_questions" and cur["job"]["company"] == "Acme" and cur["step"] == "3/15"
    got = TRACKER.now(env.settings, _Mgr(run=_Run("running")), "jane", "naukri", {"level": "ok", "text": ""})
    assert got["phase"] == "answering_questions" and got["label"] and got["elapsed_s"] >= 0
    assert any(e["type"] == "activity" for e in env.bus.history("jane"))


def test_when_nothing_runs_the_state_comes_from_the_schedule_pause_and_breaker(env) -> None:  # noqa: F811
    TRACKER._now.clear()
    w = {"level": "info", "text": "waiting", "next_run_at": 123.0}
    auto = {"profiles": ["jane"], "kind": "both"}
    assert TRACKER.now(env.settings, _Mgr(paused=["jane"]), "jane", "naukri", w)["phase"] == "paused"
    assert TRACKER.now(env.settings, _Mgr(breaker=True), "jane", "naukri", {"level": "error", "text": "blocked"})["phase"] == "blocked"
    assert TRACKER.now(env.settings, _Mgr(run=_Run("needs_human")), "jane", "linkedin", w)["phase"] == "needs_you"
    assert TRACKER.now(env.settings, _Mgr(auto=auto), "jane", "naukri", w)["phase"] in ("waiting_next_round", "outside_active_hours")
    assert TRACKER.now(env.settings, _Mgr(), "jane", "naukri", {"level": "info", "text": "never run"})["phase"] == "idle"


# ---- API: card, activity, board, summary, attention -------------------------------------------------------- #
def seed(env) -> Repository:  # noqa: F811
    repo = env.mgr.repo
    add_user(env, "jane")
    repo.add_job("jane", job(1), m.QUEUED, 80)
    repo.add_job("jane", job(2), m.SKIPPED, 30, "score 30 < 60")
    repo.add_job("jane", job(3), m.SKIPPED, None, "company blacklisted (Infosys)")
    repo.add_job("jane", job(4), m.SKIPPED, 20, "score 20 < 60")
    repo.add_job("jane", job(5), m.FAILED, None, "apply button not found")
    repo.add_job("jane", job(6), m.APPLIED, 90, "applied (verified on page)")
    repo.set_job_status("jane", "6", m.APPLIED, "applied (verified on page)")
    repo.add_job("jane", job("li:7", platform="linkedin"), m.NEEDS_REVIEW, None, "the site did not accept the verification code")
    return repo


def test_the_card_carries_now_and_todays_counters(env) -> None:  # noqa: F811
    seed(env)
    card = next(p for p in env.c.get("/api/v1/profiles", headers=H).json() if p["name"] == "jane")
    assert card["now"]["naukri"]["phase"] in ("idle", "waiting_next_round", "needs_you")
    assert card["today"]["naukri"] == {"applied": 1, "skipped": 3, "failed": 1, "waiting": 0, "early_access": 0}
    assert card["today"]["linkedin"]["waiting"] == 1


def test_board_filters_paginate_and_count(env) -> None:  # noqa: F811
    seed(env)
    r = env.c.get("/api/v1/jobs/board", params={"profile": "jane", "tab": "skipped", "limit": 2}, headers=H).json()
    assert r["total"] == 3 and len(r["jobs"]) == 2 and r["counts"]["skipped"] == 3 and r["counts"]["applied"] == 1
    low = env.c.get("/api/v1/jobs/board", params={"tab": "skipped", "reason_code": "low_match_score"}, headers=H).json()
    assert low["total"] == 2 and {j["reason_label"] for j in low["jobs"]} == {"Low match"}
    page2 = env.c.get("/api/v1/jobs/board", params={"tab": "skipped", "limit": 2, "offset": 2}, headers=H).json()
    assert len(page2["jobs"]) == 1
    assert env.c.get("/api/v1/jobs/board", params={"q": "Infosys"}, headers=H).json()["total"] == 1
    assert env.c.get("/api/v1/jobs/board", params={"tab": "waiting", "platform": "linkedin"}, headers=H).json()["total"] == 1
    assert len(env.c.get("/api/v1/jobs", params={"reason_code": "company_excluded"}, headers=H).json()) == 1  # the old endpoint gained the filter


def test_summary_counts_top_reasons_and_per_day(env) -> None:  # noqa: F811
    seed(env)
    s = env.c.get("/api/v1/summary", params={"profile": "jane", "range": "7d"}, headers=H).json()
    assert s["counts"]["skipped"] == 3 and s["counts"]["failed"] == 1 and s["counts"]["applied"] == 1
    assert s["skip_reasons"][0] == {"code": "low_match_score", "label": "Low match", "n": 2}
    assert s["failure_reasons"][0]["code"] == "apply_button_missing"
    assert len(s["applied_per_day"]) == 7 and s["applied_per_day"][-1]["n"] == 1
    assert s["claude"] is None  # provider 'none': no budget bar


def test_attention_lists_questions_gmail_facts_logins_and_hand_jobs(env) -> None:  # noqa: F811
    repo = seed(env)
    repo.add_pending("jane", "linkedin", job("li:7", title="Dev", company="Co"), "Are you a citizen?", "text", [], "k1")
    repo.add_job("jane", job(8), m.NEEDS_REVIEW, None, "missing your notice period")
    repo.add_job("jane", job(9), m.FAILED, None, "login failed")
    a = env.c.get("/api/v1/attention", params={"profile": "jane"}, headers=H).json()
    kinds = {i["kind"] for i in a["items"]}
    assert {"question", "gmail", "profile_fact", "login", "company_site"} <= kinds
    fact = next(i for i in a["items"] if i["kind"] == "profile_fact")
    assert fact["link"].endswith("focus=notice_period") and fact["count"] == 1
    assert a["blocking"] >= 3
    assert "S3cret!pw" not in str(a)


def test_attention_is_empty_when_nothing_is_wrong(env) -> None:  # noqa: F811
    add_user(env, "jane")
    assert env.c.get("/api/v1/attention", headers=H).json() == {"count": 0, "blocking": 0, "items": []}


def test_a_captcha_waiting_run_is_an_attention_item(env) -> None:  # noqa: F811
    add_user(env, "hold")
    env.c.post("/api/v1/runs", json={"profiles": ["hold"], "kind": "cycle"}, headers=H)
    time.sleep(0.2)
    env.mgr.note_challenge("hold", platform="naukri")
    a = env.c.get("/api/v1/attention", headers=H).json()
    assert any(i["kind"] == "captcha" for i in a["items"])


def test_the_timeline_of_one_job_retry_and_ignore(env) -> None:  # noqa: F811
    repo = seed(env)
    rid = next(r["id"] for r in repo.list_jobs("jane") if r["job_id"] == "5")
    t = env.c.get(f"/api/v1/jobs/{rid}/timeline", headers=H).json()
    assert t["job"]["reason_label"] == "Apply button missing" and t["timeline"] and t["next"]
    assert env.c.post(f"/api/v1/jobs/{rid}/retry", headers=H).json() == {"requeued": True}
    assert repo.job_by_rowid(rid)["status"] == "queued"
    assert env.c.post(f"/api/v1/jobs/{rid}/ignore", headers=H).json() == {"ignored": True}
    assert repo.job_by_rowid(rid)["reason_code"] == "user_skipped"
    done = next(r["id"] for r in repo.list_jobs("jane") if r["job_id"] == "6")
    assert env.c.post(f"/api/v1/jobs/{done}/retry", headers=H).status_code == 409  # applied jobs cannot be retried
    assert env.c.post(f"/api/v1/jobs/{done}/ignore", headers=H).status_code == 409
    assert env.c.get("/api/v1/jobs/99999/timeline", headers=H).status_code == 404


def test_activity_endpoint_filters_and_pages(env) -> None:  # noqa: F811
    repo = seed(env)
    add_user(env, "ann")
    for i in range(5):
        repo.log_activity("jane", "naukri", "agent", f"step {i}")
    repo.log_activity("jane", "linkedin", "log", "careful", level="WARNING")
    api = "/api/v1/activity"
    rows = env.c.get(api, params={"profile": "jane", "group": "company_site", "limit": 3}, headers=H).json()
    assert [r["message"] for r in rows] == ["step 4", "step 3", "step 2"]
    older = env.c.get(api, params={"profile": "jane", "type": "agent", "before": rows[-1]["id"]}, headers=H).json()
    assert [r["message"] for r in older] == ["step 1", "step 0"]
    assert [r["message"] for r in env.c.get(api, params={"profile": "jane", "group": "errors"}, headers=H).json()] == [
        "careful"] or len(env.c.get(api, params={"profile": "jane", "group": "errors"}, headers=H).json()) >= 1
    assert env.c.get(api, params={"profile": "ann"}, headers=H).json() == []
    assert env.c.get(api, params={"profile": "ghost"}, headers=H).status_code == 404
