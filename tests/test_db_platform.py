"""Schema v2: a Naukri-only database upgrades in place; LinkedIn jobs are namespaced; pending questions round-trip."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from app.db import models as m
from app.db.repository import Repository

OLD_V1_JOBS = """
CREATE TABLE jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, profile TEXT NOT NULL, job_id TEXT NOT NULL, url TEXT NOT NULL, title TEXT,
 company TEXT, location TEXT, score REAL, status TEXT NOT NULL, reason TEXT, data_json TEXT, applied_day TEXT, created_at TEXT NOT NULL,
 updated_at TEXT NOT NULL, UNIQUE(profile, job_id));
CREATE TABLE runs (id TEXT PRIMARY KEY, profile TEXT NOT NULL, kind TEXT NOT NULL, dry_run INTEGER NOT NULL, status TEXT NOT NULL,
 detail TEXT, started_at TEXT NOT NULL, finished_at TEXT);
CREATE TABLE schema_version (v INTEGER NOT NULL);
INSERT INTO schema_version VALUES (1);
INSERT INTO jobs(profile,job_id,url,title,status,created_at,updated_at) VALUES ('me','123','u','Old naukri job','applied','t','t');
"""


def test_existing_naukri_database_is_upgraded_in_place(tmp_path: Path) -> None:
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.executescript(OLD_V1_JOBS)
    c.close()
    repo = Repository(p)
    row = repo.list_jobs("me")[0]
    assert row["title"] == "Old naukri job" and row["platform"] == "naukri"
    assert repo.add_job("me", {"job_id": "li:999", "url": "u", "title": "LI"}, m.QUEUED, 70)
    assert repo.list_jobs("me", platform="linkedin")[0]["job_id"] == "li:999"
    assert len(repo.queued_jobs("me", 10, "linkedin")) == 1 and repo.queued_jobs("me", 10, "naukri") == []
    assert repo.profile_stats("me")["applied_naukri"] == 1


def test_same_numeric_id_on_two_platforms_does_not_collide() -> None:
    repo = Repository(":memory:")
    assert repo.add_job("me", {"job_id": "777", "url": "u"}, m.QUEUED, 1)
    assert repo.add_job("me", {"job_id": "li:777", "url": "u"}, m.QUEUED, 1)
    assert not repo.add_job("me", {"job_id": "li:777", "url": "u"}, m.QUEUED, 1)  # dedupe within a platform
    assert {j["platform"] for j in repo.list_jobs("me")} == {"naukri", "linkedin"}


def test_pending_questions_lifecycle() -> None:
    repo = Repository(":memory:")
    job = {"job_id": "li:1", "url": "https://x", "title": "PM", "company": "Acme"}
    assert repo.add_pending("me", "linkedin", job, "Do you have a clearance?", "radio", ["Yes", "No"], "k1")
    assert not repo.add_pending("me", "linkedin", job, "Do you have a clearance?", "radio", ["Yes", "No"], "k1")  # one row per question
    q = repo.list_pending("me")[0]
    assert q["options"] == ["Yes", "No"] and repo.count_pending() == 1 and repo.open_pending_for_job("me", "li:1") == 1
    repo.resolve_pending(q["id"], "answered", "No", "always")
    assert repo.count_pending() == 0 and repo.get_pending(q["id"])["answer"] == "No"
