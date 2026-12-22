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
from app.runtime.events import CURRENT_PROFILE, EventBus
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
        self.seen[profile] = {"profile_ctx": CURRENT_PROFILE.get(), "dry": self.s.effective_search(prof).dry_run,
                              "score": self.s.effective_search(prof).min_match_score}
        self.running.add(profile)
        self.max_concurrent = max(self.max_concurrent, len(self.running))
        try:
            ev = self.gate.setdefault(profile, asyncio.Event())
            if profile in self.fail:
                raise RuntimeError("boom")
            if profile.startswith("hold"):
                await ev.wait()
            else:
                await asyncio.sleep(0.3)  # long enough for the other run to overlap
            return RunOutcome(True, f"{profile} ok")
        finally:
            self.running.discard(profile)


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


def add_user(env, name: str, creds: bool = True, approved: bool = False) -> None:
    r = env.c.post("/api/v1/profiles", json={"name": name, "params": {"approved": approved}}, headers=H)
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
    assert (v["current_ctc_lpa"], v["expected_ctc_lpa"], v["notice_period_days"]) == (12, 12, 30)
    assert r.json()["credentials"] == {"email_set": True, "password_set": True}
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


def test_live_mode_needs_approval_and_explicit_confirmation(env) -> None:
    add_user(env, "unapproved")
    add_user(env, "approved", approved=True)
    live = {"kind": "apply", "dry_run": False}
    assert env.c.post("/api/v1/runs", json={"profiles": ["approved"], **live}, headers=H).status_code == 400  # no confirm_live
    r = env.c.post("/api/v1/runs", json={"profiles": ["unapproved"], "confirm_live": True, **live}, headers=H)
    assert r.status_code == 409 and "approved" in r.text
    ok = env.c.post("/api/v1/runs", json={"profiles": ["approved"], "confirm_live": True, **live}, headers=H)
    assert ok.status_code == 202 and ok.json()[0]["dry_run"] is False
    assert wait_for(lambda: statuses(env)["approved"] == "done")
    assert env.agent.seen["approved"]["dry"] is False
    # a default (dry-run) request is dry even for an approved profile
    env.c.post("/api/v1/runs", json={"profiles": ["approved"]}, headers=H)
    assert wait_for(lambda: env.agent.seen["approved"]["dry"] is True and "approved" not in env.agent.running and
                    sum(1 for r in env.c.get("/api/v1/runs", headers=H).json() if r["status"] == "done") == 2)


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
