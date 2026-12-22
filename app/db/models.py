"""SQLite schema + status constants."""
from __future__ import annotations

# Job lifecycle
QUEUED = "queued"  # passed filters + score, waiting for the apply step
APPLIED = "applied"
SKIPPED = "skipped"  # filtered out / low score
EXTERNAL = "external"  # "Apply on company site" - never auto-applied
FAILED = "failed"
NEEDS_REVIEW = "needs_review"  # a question needed a human

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    profile     TEXT NOT NULL,
    job_id      TEXT NOT NULL,
    url         TEXT NOT NULL,
    title       TEXT,
    company     TEXT,
    location    TEXT,
    score       REAL,
    status      TEXT NOT NULL,
    reason      TEXT,
    data_json   TEXT,
    applied_day TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE(profile, job_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(profile, status);

CREATE TABLE IF NOT EXISTS qa_cache (
    profile   TEXT NOT NULL,
    cache_key TEXT NOT NULL,
    question  TEXT,
    answer    TEXT NOT NULL,
    source    TEXT,
    hits      INTEGER DEFAULT 0,
    created_at TEXT NOT NULL,
    PRIMARY KEY (profile, cache_key)
);

CREATE TABLE IF NOT EXISTS qa_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    profile    TEXT NOT NULL,
    job_id     TEXT,
    question   TEXT NOT NULL,
    input_type TEXT,
    options    TEXT,
    answer     TEXT,
    source     TEXT,
    confidence REAL,
    action     TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    profile    TEXT NOT NULL,
    kind       TEXT NOT NULL,
    day        TEXT NOT NULL,
    status     TEXT NOT NULL,
    detail     TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_run_day ON run_log(profile, day);

CREATE TABLE IF NOT EXISTS kv (
    k TEXT PRIMARY KEY,
    v TEXT
);
"""

# (version, SQL) - applied once, in order. v1 adds the run table used by the web UI's run manager.
MIGRATIONS: list[tuple[int, str]] = [
    (1, """
CREATE TABLE IF NOT EXISTS runs (
    id          TEXT PRIMARY KEY,
    profile     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    dry_run     INTEGER NOT NULL,
    status      TEXT NOT NULL,
    detail      TEXT,
    started_at  TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_profile ON runs(profile, started_at);
"""),
]
