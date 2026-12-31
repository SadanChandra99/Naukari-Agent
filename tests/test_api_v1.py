from __future__ import annotations

import asyncio
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from app.api.v1 import create_v1
from app.agent import RunOutcome
from app.config import load_settings
from app.db.repository import Repository
from app.notify import Notifier
from app.runtime.events import CURRENT_PLATFORM, CURRENT_PROFILE, EventBus
from app.runtime.manager import RunManager
from app.safety import CircuitBreaker
from app.scheduler import AgentScheduler

TOKEN = "t0ken-for-tests"
H = {"Authorization": f"Bearer {TOKEN}"}


class FakeAgent:
    """Stands in for the real Agent: records what each run saw, and lets tests block/fail specific profiles."""

    def __init__(self, repo, settings) -> None:
        self.repo, self.s = repo, settings
        self.notifier = Notifier(settings.notify)
        self.running: set[str] = set()
        self.max_concurrent = 0
        self.seen: dict[str, dict] = {}
        self.fail: set[str] = set()
        self.gate: dict[str, asyncio.Event] = {}
        self._b: dict[str, CircuitBreaker] = {}

    def breaker_for(self, p: str) -> CircuitBreaker:
        return self._b.setdefault(p, CircuitBreaker(self.repo, self.s.safety, scope=p))

    async def run(self, kind: str, profile: str) -> RunOutcome:
        prof = self.s.get_profile(profile)
        key = profile + (":linkedin" if kind == "linkedin" else "")  # a (user, site) pair is one run
        self.seen[key] = {"profile_ctx": CURRENT_PROFILE.get(), "platform_ctx": CURRENT_PLATFORM.get(), "kind": kind,
                          "score": self.s.effective_search(prof).min_match_score}
        self.seen[profile] = self.seen[key] if kind != "linkedin" else self.seen.get(profile, self.seen[key])
        self.running.add(key)
        self.max_concurrent = max(self.max_concurrent, len(self.running))
        try:
            ev = self.gate.setdefault(key, asyncio.Event())
            if profile in self.fail:
                raise RuntimeError("boom")
            if profile.startswith("hold"):
                await ev.wait()
            else:
                await asyncio.sleep(0.3)  # long enough for the other run to overlap
            return RunOutcome(True, f"{key} ok")
        finally:
            self.running.discard(key)


@pytest.fixture()
def env(tmp_path: Path):
    profiles = tmp_path / "profiles"
    (profiles / "_template").mkdir(parents=True)
    (profiles / "_template" / "profile_data.yaml").write_text("name: Your Name\ntotal_experience_years: 2\nlocation: Hyderabad\n")
    cfg = tmp_path / "config.yaml"
    cfg.write_text(yaml.safe_dump({"profiles_dir": str(profiles), "storage": {"data_dir": str(tmp_path / "data")},
                                   "onboarding": {"inbox_dir": str(tmp_path / "inbox"), "processed_dir": str(tmp_path / "done"), "use_llm": False},
                                   "runtime": {"max_parallel_profiles": 3}, "llm": {"provider": "none"}}))
    settings = load_settings(cfg, env={})
    repo = Repository(settings.storage.db_path)
    agent = FakeAgent(repo, settings)
    sched = AgentScheduler(settings, agent, repo, [])
    bus = EventBus()
    mgr = RunManager(settings, sched, repo, bus)
    app = create_v1(settings, sched, repo, bus, mgr, TOKEN)
    with TestClient(app) as c:
        yield SimpleNamespace(c=c, agent=agent, settings=settings, mgr=mgr, bus=bus, profiles=profiles, sched=sched)
    repo.close()


def add_user(env, name: str, creds: bool = True) -> None:
    r = env.c.post("/api/v1/profiles", json={"name": name}, headers=H)
    assert r.status_code == 201, r.text
    if creds:
        assert env.c.put(f"/api/v1/profiles/{name}/credentials", json={"email": f"{name}@x.com", "password": "S3cret!pw"}, headers=H).status_code == 204


def wait_for(fn, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


def statuses(env) -> dict[str, str]:
    return {r["profile"]: r["status"] for r in env.c.get("/api/v1/runs", headers=H).json()}


def test_auth_is_required_but_health_is_public(env) -> None:
    assert env.c.get("/api/v1/health").status_code == 200
    assert env.c.get("/api/v1/profiles").status_code == 401
    assert env.c.get("/api/v1/profiles", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_profile_params_roundtrip_and_no_secret_leaks(env) -> None:
    add_user(env, "jane")
    r = env.c.put("/api/v1/profiles/jane", json={"current_ctc_lpa": 12, "notice_period_days": 30, "preferred_locations": ["Pune", "Hyderabad"]}, headers=H)
    assert r.status_code == 200
    v = r.json()["values"]
    assert (v["current_ctc_lpa"], v["expected_ctc_lpa"], v["notice_period_days"]) == (12, None, 30)  # never guessed
    assert r.json()["credentials"] == {"email_set": True, "password_set": True, "linkedin_email_set": False, "linkedin_password_set": False}
    everything = env.c.get("/api/v1/profiles", headers=H).text + env.c.get("/api/v1/profiles/jane", headers=H).text
    assert "S3cret!pw" not in everything
    bad = env.c.put("/api/v1/profiles/jane", json={"notice_period_days": 9999}, headers=H)
    assert bad.status_code == 422
    assert env.c.get("/api/v1/profiles/../x", headers=H).status_code in (404, 422)
    sch = env.c.get("/api/v1/schema/params", headers=H).json()
    assert {f["key"] for f in sch} >= {"current_ctc_lpa", "notice_period_days", "willing_to_relocate", "preferred_locations"}


def test_two_profiles_run_in_parallel_and_stop_independently(env) -> None:
    add_user(env, "holda")
    add_user(env, "holdb")
    r = env.c.post("/api/v1/runs", json={"profiles": ["holda", "holdb"], "kind": "cycle"}, headers=H)
    assert r.status_code == 202 and len(r.json()) == 2
    assert wait_for(lambda: env.agent.max_concurrent == 2), "runs did not overlap - they were serialised"
    assert {r["status"] for r in env.c.get("/api/v1/runs", headers=H).json()} == {"running"}
    ids = {x["profile"]: x["id"] for x in r.json()}
    assert env.c.post(f"/api/v1/runs/{ids['holda']}/stop", headers=H).status_code == 200
    s = statuses(env)
    assert s["holda"] == "stopped" and s["holdb"] == "running"  # stopping one leaves the other alone
    env.agent.gate["holdb"].set() if "holdb" in env.agent.gate else None
    assert wait_for(lambda: statuses(env)["holdb"] == "done")


def test_one_failure_does_not_affect_another_run(env) -> None:
    add_user(env, "good")
    add_user(env, "bad")
    env.agent.fail.add("bad")
    env.c.post("/api/v1/runs", json={"profiles": ["good", "bad"]}, headers=H)
    assert wait_for(lambda: set(statuses(env).values()) == {"done", "failed"})
    s = statuses(env)
    assert s["good"] == "done" and s["bad"] == "failed"


def test_same_profile_cannot_run_twice_and_missing_credentials_are_rejected(env) -> None:
    add_user(env, "holdc")
    add_user(env, "nocreds", creds=False)
    assert env.c.post("/api/v1/runs", json={"profiles": ["holdc"]}, headers=H).status_code == 202
    assert env.c.post("/api/v1/runs", json={"profiles": ["holdc"]}, headers=H).status_code == 409
    r = env.c.post("/api/v1/runs", json={"profiles": ["nocreds"]}, headers=H)
    assert r.status_code == 422 and "credentials" in r.text
    env.agent.gate["holdc"].set()


def test_every_run_is_live_and_the_removed_dry_run_fields_are_rejected(env) -> None:
    add_user(env, "plain")  # no approval step exists any more: a new user can run straight away
    r = env.c.post("/api/v1/runs", json={"profiles": ["plain"], "kind": "apply"}, headers=H)
    assert r.status_code == 202 and "dry_run" not in r.json()[0]
    assert wait_for(lambda: statuses(env)["plain"] == "done")
    for gone in ({"dry_run": True}, {"confirm_live": True}):
        assert env.c.post("/api/v1/runs", json={"profiles": ["plain"], **gone}, headers=H).status_code == 422, gone
    assert "approved" not in {f["key"] for f in env.c.get("/api/v1/schema/params", headers=H).json()}
    assert "dry_run_only" not in env.c.get("/api/v1/profiles/plain", headers=H).json()


def test_changing_a_parameter_applies_to_the_next_run_without_restart(env) -> None:
    add_user(env, "jane")
    env.c.post("/api/v1/runs", json={"profiles": ["jane"]}, headers=H)
    assert wait_for(lambda: statuses(env).get("jane") == "done")
    assert env.agent.seen["jane"]["score"] == 70
    env.c.put("/api/v1/profiles/jane", json={"min_match_score": 90}, headers=H)
    env.c.post("/api/v1/runs", json={"profiles": ["jane"]}, headers=H)
    assert wait_for(lambda: env.agent.seen["jane"]["score"] == 90)


def test_events_are_tagged_per_profile(env) -> None:
    add_user(env, "ea")
    add_user(env, "eb")
    env.c.post("/api/v1/runs", json={"profiles": ["ea", "eb"]}, headers=H)
    assert wait_for(lambda: set(statuses(env).values()) == {"done"})
    for p in ("ea", "eb"):
        evs = env.c.get(f"/api/v1/profiles/{p}/logs", headers=H).json()
        assert evs and all(e["profile"] == p for e in evs)
        assert {e["data"].get("status") for e in evs if e["type"] == "run"} >= {"running", "done"}


def docx_bytes(tmp: Path, text: str) -> bytes:
    f = tmp / "cv.docx"
    with zipfile.ZipFile(f, "w") as z:
        z.writestr("word/document.xml", "<w:document>" + "".join(f"<w:p><w:t>{ln}</w:t></w:p>" for ln in text.splitlines()) + "</w:document>")
    return f.read_bytes()


def test_cv_upload_preview_create_and_limits(env, tmp_path: Path) -> None:
    cv = (Path(__file__).parent / "fixtures" / "sample_cv.txt").read_text()
    blob = docx_bytes(tmp_path, cv)
    pv = env.c.post("/api/v1/cv/preview", files={"file": ("cv.docx", blob)}, headers=H)
    assert pv.status_code == 200 and pv.json()["name"] == "Ravi Kumar" and "Java" in pv.json()["skills"]
    made = env.c.post("/api/v1/profiles/from-cv", files={"file": ("cv.docx", blob)}, headers=H)
    assert made.status_code == 201 and made.json()["name"] == "Ravi_Kumar"
    assert made.json()["values"]["preferred_locations"][0] == "Hyderabad"
    assert env.c.post("/api/v1/profiles/from-cv", files={"file": ("cv.docx", blob)}, headers=H).status_code == 409  # duplicate
    assert env.c.post("/api/v1/cv/preview", files={"file": ("cv.exe", b"x")}, headers=H).status_code == 415
    assert env.c.post("/api/v1/cv/preview", files={"file": ("cv.pdf", b"x" * (5 * 1024 * 1024 + 10))}, headers=H).status_code == 413


def test_csv_export_neutralises_formulas(env) -> None:
    env.agent.repo.add_job("jane", {"job_id": "1", "url": "u", "title": "=HYPERLINK(\"x\")", "company": "Acme"}, "applied", 80)
    r = env.c.get("/api/v1/jobs.csv?profile=jane", headers=H)
    assert r.status_code == 200 and "'=HYPERLINK" in r.text


def test_delete_keeps_data(env) -> None:
    add_user(env, "gone")
    r = env.c.delete("/api/v1/profiles/gone", headers=H)
    assert r.status_code == 200 and r.json()["kept_as"].startswith("_deleted_")
    assert (env.profiles / r.json()["kept_as"]).exists()
    assert env.c.get("/api/v1/profiles/gone", headers=H).status_code == 404


def test_repeat_schedule_starts_runs_skips_busy_and_stops(env) -> None:
    add_user(env, "rep1")
    add_user(env, "rep2")
    body = {"profiles": ["rep1", "rep2"], "interval_minutes": 30, "kind": "cycle"}
    r = env.c.post("/api/v1/auto/start", json=body, headers=H)
    assert r.status_code == 200 and r.json()["active"] and r.json()["interval_minutes"] == 30, r.text
    assert wait_for(lambda: len(env.c.get("/api/v1/runs", headers=H).json()) == 2), "first round did not start both users"
    assert wait_for(lambda: env.agent.max_concurrent == 2)  # both at once
    env.mgr._auto_round(env.mgr.auto)  # next round while both are still busy -> nothing new starts
    assert len(env.c.get("/api/v1/runs", headers=H).json()) == 2
    assert env.c.get("/api/v1/auto", headers=H).json()["rounds"] == 1
    assert env.c.post("/api/v1/auto/stop", headers=H).json()["active"] is False
    assert not env.mgr._auto_file.exists()


def test_repeat_schedule_validation(env) -> None:
    add_user(env, "v1")
    add_user(env, "v2")
    base = {"profiles": ["v1"], "kind": "cycle"}
    assert env.c.post("/api/v1/auto/start", json={**base, "interval_minutes": 2}, headers=H).status_code == 400  # below the 5 min floor
    assert env.c.post("/api/v1/auto/start", json={**base, "interval_minutes": 0}, headers=H).status_code == 422
    assert env.c.post("/api/v1/auto/start", json={**base, "interval_minutes": 30, "dry_run": True}, headers=H).status_code == 422  # removed field
    assert env.c.post("/api/v1/auto/start", json={**base, "profiles": ["v2"], "interval_minutes": 30}, headers=H).status_code == 200  # no approval gate
    env.c.post("/api/v1/auto/stop", headers=H)
    assert env.c.post("/api/v1/auto/start", json={**base, "profiles": ["ghost"], "interval_minutes": 30}, headers=H).status_code == 404
    assert env.c.get("/api/v1/auto", headers=H).json()["active"] is False


def test_repeat_schedule_is_restored_after_restart(env) -> None:
    add_user(env, "keep")
    env.c.post("/api/v1/auto/start", json={"profiles": ["keep"], "interval_minutes": 15}, headers=H)
    saved = env.mgr._auto_file.read_text()
    env.mgr.stop_auto(clear=False)  # what a shutdown does: keep the file
    assert env.mgr.auto is None and env.mgr._auto_file.read_text() == saved
    env.c.portal.call(env.mgr.restore_auto)  # lifespan runs this inside the event loop
    assert env.mgr.auto and env.mgr.auto["interval_minutes"] == 15
    env.mgr.stop_auto()


def test_users_from_different_professions_get_their_own_config(env, tmp_path: Path) -> None:
    """A marketer and a product manager are onboarded from CVs alone: nothing from another domain (or a hard-coded city) leaks in."""
    fx = Path(__file__).parent / "fixtures"
    made = {}
    for fname, name in (("cv_marketing.txt", "Priya_Nair"), ("cv_product.txt", "Arjun_Mehta")):
        r = env.c.post("/api/v1/profiles/from-cv", files={"file": ("cv.docx", docx_bytes(tmp_path, (fx / fname).read_text()))}, headers=H)
        assert r.status_code == 201 and r.json()["name"] == name, r.text
        made[name] = r.json()["values"]
    m, p = made["Priya_Nair"], made["Arjun_Mehta"]
    assert m["keywords"][0] == "Senior Digital Marketing Manager" and m["locations"] == ["Mumbai"] and m["location"] == "Mumbai"
    assert p["keywords"][0] == "Senior Product Manager" and p["locations"] == ["Bengaluru"] and p["location"] == "Bengaluru"
    for v in (m, p):  # facts a CV cannot hold are NOT filled in
        assert (v["current_ctc_lpa"], v["expected_ctc_lpa"], v["notice_period_days"]) == (None, None, None)
        assert not any("Developer" in k or "Java" in k for k in v["keywords"])
    assert set(env.c.get("/api/v1/profiles/Priya_Nair", headers=H).json()["defaulted"]) >= {"current_ctc_lpa", "notice_period_days"}


def test_notes_and_preferred_companies_roundtrip(env) -> None:
    add_user(env, "sam")
    r = env.c.put("/api/v1/profiles/sam", json={"notes": "Remote only. Startups preferred.", "company_whitelist": ["Acme", "Globex"]}, headers=H)
    assert r.status_code == 200
    v = r.json()["values"]
    assert v["notes"] == "Remote only. Startups preferred." and v["company_whitelist"] == ["Acme", "Globex"]
    assert env.c.put("/api/v1/profiles/sam", json={"notes": "x" * 601}, headers=H).status_code == 422


def test_visibility_plan_and_apply_endpoints_enforce_truthfulness(env, tmp_path: Path) -> None:
    from app.optimizer.market import aggregate
    from app.optimizer.plan import build_plan, save_plan
    add_user(env, "pat")
    folder = Path(env.agent.s.profiles_dir) / "pat"
    (folder / "profile_data.yaml").write_text("name: Pat\ntotal_experience_years: 6\ncurrent_role: Content Lead\nskills: [{name: SEO, years: 4}, Copywriting]\n")
    assert env.c.get("/api/v1/profiles/pat/visibility", headers=H).json()["plan"] is None
    from app.config import ProfileData
    from app.jobs import JobPosting
    data = ProfileData(name="Pat", total_experience_years=6, current_role="Content Lead", skills=[{"name": "SEO", "years": 4}, "Copywriting"])
    save_plan(folder, build_plan(data, aggregate([JobPosting(job_id="1", url="u", title="Content Lead", skills=["SEO", "Canva"])])))
    got = env.c.get("/api/v1/profiles/pat/visibility", headers=H).json()
    assert got["plan"]["headline"].startswith("Content Lead") and got["can_edit_skills"] == ["SEO", "Copywriting"]
    assert [g["skill"] for g in got["plan"]["gaps"]] == ["Canva"]
    bad = env.c.post("/api/v1/profiles/pat/visibility/apply", json={"skills": ["SEO", "Canva"]}, headers=H)
    assert bad.status_code == 422 and "Canva" in bad.text  # a skill the user lacks is refused server-side
    assert env.c.post("/api/v1/profiles/pat/visibility/apply", json={"headline": "x" * 251}, headers=H).status_code == 422
    ok = env.c.post("/api/v1/profiles/pat/visibility/apply", json={"headline": got["plan"]["headline"], "skills": ["SEO"]}, headers=H)
    assert ok.status_code == 200 and ok.json()["applied"] == ["headline", "skills"]
    assert env.c.get("/api/v1/profiles/ghost/visibility", headers=H).status_code in (404, 422)


# ------------------------------------------------------------------------------------------------ LinkedIn + the inbox
def _queue_pending(env, user: str = "lia", job_id: str = "li:55", options=("Yes", "No")):
    repo = env.agent.repo
    repo.add_job(user, {"job_id": job_id, "url": "https://www.linkedin.com/jobs/view/55/", "title": "PM", "company": "Acme", "platform": "linkedin"},
                 "needs_input", 80)
    repo.add_pending(user, "linkedin", {"job_id": job_id, "title": "PM", "company": "Acme", "url": "u"}, "Do you hold a pilot licence?", "radio", list(options), "key1")
    return repo.list_pending(user)[0]["id"]


def test_linkedin_login_is_stored_apart_from_naukri_and_never_returned(env) -> None:
    add_user(env, "lia", creds=True)
    r = env.c.put("/api/v1/profiles/lia/credentials", json={"email": "lia@li.com", "password": "Li#Secret1", "platform": "linkedin"}, headers=H)
    assert r.status_code == 204
    cred = env.c.get("/api/v1/profiles/lia", headers=H).json()["credentials"]
    assert cred == {"email_set": True, "password_set": True, "linkedin_email_set": True, "linkedin_password_set": True}
    everything = env.c.get("/api/v1/profiles/lia", headers=H).text + env.c.get("/api/v1/profiles", headers=H).text
    assert "Li#Secret1" not in everything and "lia@li.com" not in everything
    assert env.c.put("/api/v1/profiles/lia/credentials", json={"email": "a@b.co", "password": "x", "platform": "facebook"}, headers=H).status_code == 422


def test_linkedin_preferences_roundtrip_through_the_same_form_schema(env) -> None:
    add_user(env, "lib")
    keys = {f["key"] for f in env.c.get("/api/v1/schema/params", headers=H).json()}
    assert {"li_enabled", "li_keywords", "li_locations", "li_work_modes", "li_experience_levels", "li_easy_apply", "li_external_apply",
            "li_max_applications_per_day"} <= keys
    r = env.c.put("/api/v1/profiles/lib", json={"li_enabled": True, "li_keywords": ["Product Manager"], "li_work_modes": ["remote"],
                                                "li_max_applications_per_day": 10}, headers=H)
    v = r.json()["values"]
    assert v["li_enabled"] is True and v["li_keywords"] == ["Product Manager"] and v["li_max_applications_per_day"] == 10
    assert v["li_easy_apply"] is True and v["li_max_applications_per_run"] == 5  # conservative defaults


def test_linkedin_run_needs_the_linkedin_login_not_the_naukri_one(env) -> None:
    add_user(env, "lic", creds=False)  # no Naukri login at all
    off = env.c.post("/api/v1/runs", json={"profiles": ["lic"], "kind": "linkedin"}, headers=H)
    assert off.status_code == 422 and "switched off" in off.text
    env.c.put("/api/v1/profiles/lic", json={"li_enabled": True}, headers=H)
    no_login = env.c.post("/api/v1/runs", json={"profiles": ["lic"], "kind": "linkedin"}, headers=H)
    assert no_login.status_code == 422 and "LinkedIn login" in no_login.text
    env.c.put("/api/v1/profiles/lic/credentials", json={"email": "c@li.com", "password": "pw", "platform": "linkedin"}, headers=H)
    ok = env.c.post("/api/v1/runs", json={"profiles": ["lic"], "kind": "linkedin"}, headers=H)
    assert ok.status_code == 202 and ok.json()[0]["kind"] == "linkedin"
    assert wait_for(lambda: statuses(env)["lic"] == "done")
    # the same user still cannot start a Naukri run without a Naukri login
    assert env.c.post("/api/v1/runs", json={"profiles": ["lic"], "kind": "cycle"}, headers=H).status_code == 422


def test_repeat_schedule_accepts_linkedin_and_both(env) -> None:
    add_user(env, "lid")
    env.c.put("/api/v1/profiles/lid", json={"li_enabled": True}, headers=H)
    env.c.put("/api/v1/profiles/lid/credentials", json={"email": "d@li.com", "password": "pw", "platform": "linkedin"}, headers=H)
    for kind in ("linkedin", "both"):
        r = env.c.post("/api/v1/auto/start", json={"profiles": ["lid"], "interval_minutes": 30, "kind": kind}, headers=H)
        assert r.status_code == 200 and r.json()["kind"] == kind, r.text
        env.c.post("/api/v1/auto/stop", headers=H)
    assert env.c.post("/api/v1/auto/start", json={"profiles": ["lid"], "interval_minutes": 30, "kind": "bogus"}, headers=H).status_code == 422


def test_inbox_lists_open_questions_and_answering_requeues_the_job(env) -> None:
    add_user(env, "lie")
    qid = _queue_pending(env, "lie")
    got = env.c.get("/api/v1/questions?profile=lie", headers=H).json()
    assert got["open"] == 1 and got["questions"][0]["question"] == "Do you hold a pilot licence?" and got["questions"][0]["options"] == ["Yes", "No"]
    assert env.c.post(f"/api/v1/questions/{qid}/answer", json={"answer": "Maybe"}, headers=H).status_code == 422  # must be one of the options
    ok = env.c.post(f"/api/v1/questions/{qid}/answer", json={"answer": "No", "remember": "job"}, headers=H)
    assert ok.status_code == 200 and ok.json()["requeued"] is True
    job = next(j for j in env.agent.repo.list_jobs("lie") if j["job_id"] == "li:55")
    assert job["status"] == "queued" and env.c.get("/api/v1/questions", headers=H).json()["open"] == 0
    assert env.c.post(f"/api/v1/questions/{qid}/answer", json={"answer": "No"}, headers=H).status_code == 404  # already answered


def test_answering_with_always_saves_a_permanent_custom_answer(env) -> None:
    add_user(env, "lif")
    qid = _queue_pending(env, "lif")
    assert env.c.post(f"/api/v1/questions/{qid}/answer", json={"answer": "No", "remember": "always"}, headers=H).status_code == 200
    saved = yaml.safe_load((env.profiles / "lif" / "profile_data.yaml").read_text())["custom_answers"]
    assert len(saved) == 1 and saved[0]["answer"] == "No"
    import re as _re
    assert _re.search(saved[0]["match"], "Do you hold a pilot licence?", _re.I) and not _re.search(saved[0]["match"], "Do you hold a boat licence?", _re.I)


def test_skipping_a_question_drops_the_job_and_its_other_questions(env) -> None:
    add_user(env, "lig")
    qid = _queue_pending(env, "lig")
    env.agent.repo.add_pending("lig", "linkedin", {"job_id": "li:55", "title": "PM", "company": "Acme", "url": "u"}, "Another?", "text", [], "key2")
    assert env.c.post(f"/api/v1/questions/{qid}/skip", headers=H).status_code == 200
    assert env.c.get("/api/v1/questions", headers=H).json()["open"] == 0
    assert next(j for j in env.agent.repo.list_jobs("lig") if j["job_id"] == "li:55")["status"] == "skipped"


def test_jobs_can_be_filtered_by_platform_and_csv_has_the_column(env) -> None:
    add_user(env, "lih")
    repo = env.agent.repo
    repo.add_job("lih", {"job_id": "9", "url": "u", "title": "N job"}, "applied", 80)
    repo.add_job("lih", {"job_id": "li:9", "url": "u", "title": "L job"}, "applied", 80)
    assert [j["title"] for j in env.c.get("/api/v1/jobs?profile=lih&platform=linkedin", headers=H).json()] == ["L job"]
    assert [j["title"] for j in env.c.get("/api/v1/jobs?profile=lih&platform=naukri", headers=H).json()] == ["N job"]
    assert env.c.get("/api/v1/jobs?platform=indeed", headers=H).status_code == 422
    assert env.c.get("/api/v1/jobs.csv?profile=lih", headers=H).text.splitlines()[0].startswith("profile,platform,")
    assert env.c.get("/api/v1/profiles/lih", headers=H).json()["stats"]["applied_linkedin"] == 1


# ------------------------------------------------------------------------------------------------ Naukri + LinkedIn side by side
def li_user(env, name: str) -> None:
    add_user(env, name)
    env.c.put(f"/api/v1/profiles/{name}", json={"li_enabled": True}, headers=H)
    env.c.put(f"/api/v1/profiles/{name}/credentials", json={"email": f"{name}@li.com", "password": "pw", "platform": "linkedin"}, headers=H)


def start(env, profiles, kind):
    return env.c.post("/api/v1/runs", json={"profiles": profiles, "kind": kind}, headers=H)


def runs_of(env, profile):
    return [r for r in env.c.get(f"/api/v1/runs?profile={profile}", headers=H).json()]


def test_the_same_user_runs_naukri_and_linkedin_at_the_same_time(env) -> None:
    li_user(env, "holdx")
    assert start(env, ["holdx"], "cycle").status_code == 202
    assert start(env, ["holdx"], "linkedin").status_code == 202  # used to be refused: "already has a run in progress"
    assert wait_for(lambda: env.agent.max_concurrent == 2), "the Naukri and LinkedIn runs of one user were serialised"
    card = env.c.get("/api/v1/profiles/holdx", headers=H).json()
    assert (card["status_naukri"], card["status_linkedin"], card["status"]) == ("running", "running", "running")
    assert {r["platform"] for r in runs_of(env, "holdx")} == {"naukri", "linkedin"}
    # but one site cannot run twice for the same user
    assert start(env, ["holdx"], "cycle").status_code == 409 and "Naukri" in start(env, ["holdx"], "cycle").text
    assert start(env, ["holdx"], "linkedin").status_code == 409 and "Linkedin" in start(env, ["holdx"], "linkedin").text
    # stopping LinkedIn leaves Naukri running
    assert env.c.post("/api/v1/profiles/holdx/stop?platform=linkedin", headers=H).json() == {"stopped": True}
    card = env.c.get("/api/v1/profiles/holdx", headers=H).json()
    assert card["status_linkedin"] != "running" and card["status_naukri"] == "running"
    env.agent.gate["holdx"].set()
    assert wait_for(lambda: env.c.get("/api/v1/profiles/holdx", headers=H).json()["status_naukri"] == "idle")


def test_stopping_without_a_platform_stops_every_site_of_that_user(env) -> None:
    li_user(env, "holdy")
    start(env, ["holdy"], "cycle")
    start(env, ["holdy"], "linkedin")
    assert wait_for(lambda: env.agent.max_concurrent == 2)
    assert env.c.post("/api/v1/profiles/holdy/stop", headers=H).json() == {"stopped": True}
    assert wait_for(lambda: all(r["status"] == "stopped" for r in runs_of(env, "holdy")))


def test_several_users_run_on_both_sites_at_once(env) -> None:
    env.sched._sem = asyncio.Semaphore(8)  # the real default is 6 browsers
    for n in ("holda", "holdb", "holdc"):
        li_user(env, n)
    r = start(env, ["holda", "holdb", "holdc"], "both")
    assert r.status_code == 202 and len(r.json()) == 6  # 'both' = a Naukri run and a LinkedIn run per user, started together
    assert {(x["profile"], x["platform"]) for x in r.json()} == {(n, p) for n in ("holda", "holdb", "holdc") for p in ("naukri", "linkedin")}
    assert wait_for(lambda: env.agent.max_concurrent == 6), f"only {env.agent.max_concurrent} of 6 ran at the same time"
    for n in ("holda", "holdb", "holdc"):
        assert env.agent.seen[n]["platform_ctx"] == "naukri" and env.agent.seen[n + ":linkedin"]["platform_ctx"] == "linkedin"
    assert env.agent.seen["holda:linkedin"]["profile_ctx"] == "holda"
    for k in list(env.agent.gate):
        env.agent.gate[k].set()
    assert wait_for(lambda: {x["status"] for x in env.c.get("/api/v1/runs", headers=H).json()} == {"done"})


def test_both_only_starts_linkedin_for_users_who_switched_it_on(env) -> None:
    add_user(env, "plainn")  # LinkedIn off
    li_user(env, "withli")
    r = start(env, ["plainn", "withli"], "both")
    assert sorted((x["profile"], x["platform"]) for x in r.json()) == [("plainn", "naukri"), ("withli", "linkedin"), ("withli", "naukri")]


def test_a_linkedin_security_check_flags_only_the_linkedin_run(env) -> None:
    li_user(env, "holdz")
    start(env, ["holdz"], "cycle")
    start(env, ["holdz"], "linkedin")
    assert wait_for(lambda: env.agent.max_concurrent == 2)
    env.bus.publish("holdz", "challenge", "notify[challenge] LinkedIn security check", {"platform": "linkedin"})
    by_platform = {r["platform"]: r["status"] for r in runs_of(env, "holdz")}
    assert by_platform == {"naukri": "running", "linkedin": "needs_human"}
    env.bus.publish("holdz", "challenge_solved", "solved", {"platform": "linkedin"})
    assert {r["platform"]: r["status"] for r in runs_of(env, "holdz")} == {"naukri": "running", "linkedin": "running"}
    for k in list(env.agent.gate):
        env.agent.gate[k].set()


def test_the_repeat_schedule_starts_each_site_independently(env) -> None:
    li_user(env, "holdr")
    env.c.post("/api/v1/auto/start", json={"profiles": ["holdr"], "interval_minutes": 30, "kind": "both"}, headers=H)
    assert wait_for(lambda: len(runs_of(env, "holdr")) == 2)  # round 1: Naukri + LinkedIn together
    env.agent.gate["holdr"].set()  # finish only the Naukri run
    assert wait_for(lambda: env.c.get("/api/v1/profiles/holdr", headers=H).json()["status_naukri"] == "idle")
    env.mgr._auto_round(env.mgr.auto)  # round 2: LinkedIn is still busy, Naukri is free -> only Naukri starts
    runs = runs_of(env, "holdr")
    assert len(runs) == 3 and sum(1 for r in runs if r["platform"] == "naukri") == 2 and sum(1 for r in runs if r["platform"] == "linkedin") == 1
    env.c.post("/api/v1/auto/stop", headers=H)
    for k in list(env.agent.gate):
        env.agent.gate[k].set()


def test_profile_cards_carry_separate_numbers_for_each_site(env) -> None:
    add_user(env, "cardu")
    repo = env.agent.repo
    repo.add_job("cardu", {"job_id": "1", "url": "u", "title": "n"}, "applied", 80)
    repo.add_job("cardu", {"job_id": "2", "url": "u", "title": "n2"}, "queued", 80)
    repo.add_job("cardu", {"job_id": "li:1", "url": "u", "title": "l"}, "applied", 80)
    repo.add_job("cardu", {"job_id": "li:2", "url": "u", "title": "l2"}, "needs_input", 80)
    repo.log_run("cardu", "linkedin", "ok", "x")
    repo.log_run("cardu", "cycle", "ok", "y")
    bp = env.c.get("/api/v1/profiles/cardu", headers=H).json()["by_platform"]
    assert (bp["naukri"]["applied_total"], bp["naukri"]["queued"], bp["naukri"]["needs_input"]) == (1, 1, 0)
    assert (bp["linkedin"]["applied_total"], bp["linkedin"]["queued"], bp["linkedin"]["needs_input"]) == (1, 0, 1)
    assert bp["linkedin"]["last_run"]["kind"] == "linkedin" and bp["naukri"]["last_run"]["kind"] == "cycle"


def test_per_run_counters_never_leak_between_parallel_runs() -> None:
    """The cycle loop used to read a counter stored on the shared Agent, so a parallel run (another user, or the same user's other site)
    could overwrite it and end the loop early."""
    import contextvars
    var: contextvars.ContextVar[int] = contextvars.ContextVar("applied", default=0)

    async def run(n: int, delay: float) -> int:
        var.set(n)
        await asyncio.sleep(delay)
        return var.get()

    async def both():
        return await asyncio.gather(asyncio.create_task(run(7, 0.05)), asyncio.create_task(run(3, 0.01)))
    assert asyncio.run(both()) == [7, 3]
    from app.agent import Agent
    from app.config import Settings
    agent = Agent(Settings(), Repository(":memory:"), Notifier(Settings().notify), None)  # type: ignore[arg-type]
    assert isinstance(agent._applied_var, contextvars.ContextVar) and not hasattr(agent, "_last_applied")  # no state shared between runs


def test_block_timers_reset_per_site(env) -> None:
    add_user(env, "blk")
    for scope in ("blk", "blk:linkedin"):
        env.agent.breaker_for(scope).record_failure("HTTP 999", severe=True)
    card = env.c.get("/api/v1/profiles/blk", headers=H).json()
    assert (card["status_naukri"], card["status_linkedin"]) == ("blocked", "blocked")
    env.c.post("/api/v1/profiles/blk/reset-breaker?platform=linkedin", headers=H)
    card = env.c.get("/api/v1/profiles/blk", headers=H).json()
    assert (card["status_naukri"], card["status_linkedin"]) == ("blocked", "idle")  # LinkedIn is free again, Naukri still waits
    env.c.post("/api/v1/profiles/blk/reset-breaker", headers=H)
    assert env.c.get("/api/v1/profiles/blk", headers=H).json()["status_naukri"] == "idle"


def test_closing_the_live_event_stream_while_a_read_is_pending_does_not_crash() -> None:
    """The traceback seen in production: cancelling the pending read and calling aclose() at once raised
    'aclose(): asynchronous generator is already running'. Cancel, wait for the task, then close."""
    async def naive():
        stream = EventBus().stream(None, 0)
        nxt = asyncio.ensure_future(stream.__anext__())
        await asyncio.sleep(0.05)  # the read is waiting for an event
        nxt.cancel()
        await stream.aclose()

    async def fixed():
        stream = EventBus().stream(None, 0)
        nxt = asyncio.ensure_future(stream.__anext__())
        await asyncio.sleep(0.05)
        nxt.cancel()
        await asyncio.gather(nxt, return_exceptions=True)
        await stream.aclose()
    with pytest.raises(RuntimeError, match="already running"):
        asyncio.run(naive())
    asyncio.run(fixed())


def test_every_applying_run_refreshes_the_profile_first_when_due_per_user(env) -> None:
    add_user(env, "fresh")
    from app.agent import Agent
    s = env.mgr.s
    agent = Agent(s, repo=env.mgr.repo, notifier=None, llm=None)  # the real decision logic (the harness's agent is a fake)
    prof = s.get_profile("fresh")
    assert agent.refresh_due(prof)                                   # never refreshed -> update first, then search + apply
    env.mgr.repo.kv_set("profile_refreshed_at:fresh", str(time.time() - 10 * 60))
    assert not agent.refresh_due(prof)                               # 10 min later: just search and apply
    env.mgr.repo.kv_set("profile_refreshed_at:fresh", str(time.time() - 31 * 60))
    assert agent.refresh_due(prof)                                   # 31 min later: refresh again, before applying
    env.mgr.repo.kv_set("profile_refreshed_at:fresh", str(time.time() - 29.9 * 60))
    assert agent.refresh_due(prof)                                   # a 30-min schedule never slips to 60 (timing slack)
    # the interval is the USER's own setting (saved from the form), 0 = before every run
    r = env.c.put("/api/v1/profiles/fresh", json={"refresh_every_minutes": 0}, headers=H)
    assert r.status_code == 200, r.text
    env.mgr.repo.kv_set("profile_refreshed_at:fresh", str(time.time()))
    assert agent.refresh_due(s.get_profile("fresh"))
    r = env.c.put("/api/v1/profiles/fresh", json={"refresh_every_minutes": 120}, headers=H)
    env.mgr.repo.kv_set("profile_refreshed_at:fresh", str(time.time() - 60 * 60))
    assert not agent.refresh_due(s.get_profile("fresh"))             # 60 min < 120


def test_teach_accepts_a_json_body_and_validates_it(env) -> None:
    add_user(env, "tch")
    assert env.c.post("/api/v1/profiles/tch/teach", json={}, headers=H).status_code == 422
    r = env.c.post("/api/v1/profiles/tch/teach", json={"job_id": "nope"}, headers=H)
    assert r.status_code in (404, 409), r.text  # a real body is read (404 unknown job; 409 when the test env is headless), never 'body: Field required'
    assert "Field required" not in r.text
