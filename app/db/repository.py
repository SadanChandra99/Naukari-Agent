"""SQLite repository (stdlib sqlite3; calls are short so a lock-guarded connection is enough)."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from app.db import models as m


class Repository:
    def __init__(self, path: str | Path, tz: str = "UTC") -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.tz = ZoneInfo(tz)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA busy_timeout=5000")  # other processes (agents, dashboard) may hold the write lock briefly
            self._conn.executescript(m.SCHEMA)
            self._migrate()

    def _migrate(self) -> None:
        """Versioned migrations: append to db.models.MIGRATIONS (never edit old entries)."""
        self._conn.execute("CREATE TABLE IF NOT EXISTS schema_version (v INTEGER NOT NULL)")
        row = self._conn.execute("SELECT MAX(v) FROM schema_version").fetchone()
        current = row[0] or 0
        for version, sql in m.MIGRATIONS:
            if version > current:
                self._conn.executescript(sql)
                self._conn.execute("INSERT INTO schema_version(v) VALUES(?)", (version,))

    # ---- plumbing --------------------------------------------------------- #
    def _now(self) -> str:
        return datetime.now(self.tz).isoformat(timespec="seconds")

    def today(self) -> str:
        return datetime.now(self.tz).date().isoformat()

    def _run(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def _all(self, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- jobs ------------------------------------------------------------- #
    def job_exists(self, profile: str, job_id: str) -> bool:
        return bool(self._all("SELECT 1 FROM jobs WHERE profile=? AND job_id=?", (profile, job_id)))

    def add_job(self, profile: str, job: dict[str, Any], status: str, score: float | None, reason: str = "") -> bool:
        """Insert a job. Returns False if (profile, job_id) already exists (dedupe)."""
        now = self._now()
        cur = self._run(
            "INSERT OR IGNORE INTO jobs(profile,job_id,url,title,company,location,score,status,reason,data_json,"
            "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (profile, job["job_id"], job["url"], job.get("title"), job.get("company"), job.get("location"),
             score, status, reason, json.dumps(job, default=str), now, now),
        )
        return cur.rowcount == 1

    def set_job_status(self, profile: str, job_id: str, status: str, reason: str = "") -> None:
        day = self.today() if status == m.APPLIED else None
        self._run("UPDATE jobs SET status=?, reason=?, applied_day=COALESCE(?,applied_day), updated_at=? "
                  "WHERE profile=? AND job_id=?", (status, reason, day, self._now(), profile, job_id))

    def queued_jobs(self, profile: str, limit: int) -> list[dict[str, Any]]:
        """Queued jobs, FRESHEST first (by posted age), ties broken by match score."""
        rows = self._all("SELECT * FROM jobs WHERE profile=? AND status=?", (profile, m.QUEUED))
        for r in rows:
            r["data"] = json.loads(r.pop("data_json") or "{}")
        rows.sort(key=lambda r: (r["data"].get("posted_hours") if r["data"].get("posted_hours") is not None else 1e9,
                                 -(r["score"] or 0)))
        return rows[:limit]

    def count_queued(self, profile: str) -> int:
        return self._all("SELECT COUNT(*) c FROM jobs WHERE profile=? AND status=?", (profile, m.QUEUED))[0]["c"]

    def count_applied_today(self, profile: str) -> int:
        return self._all("SELECT COUNT(*) c FROM jobs WHERE profile=? AND status=? AND applied_day=?",
                         (profile, m.APPLIED, self.today()))[0]["c"]

    def list_jobs(self, profile: str | None = None, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        q, p = "SELECT id,profile,job_id,url,title,company,location,score,status,reason,updated_at FROM jobs WHERE 1=1", []
        if profile:
            q += " AND profile=?"
            p.append(profile)
        if status:
            q += " AND status=?"
            p.append(status)
        return self._all(q + " ORDER BY id DESC LIMIT ?", (*p, limit))

    # ---- Q&A cache + log -------------------------------------------------- #
    def cache_get(self, profile: str, key: str) -> str | None:
        rows = self._all("SELECT answer FROM qa_cache WHERE profile=? AND cache_key=?", (profile, key))
        if not rows:
            return None
        self._run("UPDATE qa_cache SET hits=hits+1 WHERE profile=? AND cache_key=?", (profile, key))
        return rows[0]["answer"]

    def cache_put(self, profile: str, key: str, question: str, answer: str, source: str) -> None:
        self._run("INSERT OR REPLACE INTO qa_cache(profile,cache_key,question,answer,source,created_at) "
                  "VALUES(?,?,?,?,?,?)", (profile, key, question, answer, source, self._now()))

    def log_qa(self, profile: str, job_id: str | None, question: str, input_type: str, options: list[str],
               answer: str | None, source: str, confidence: float, action: str) -> None:
        self._run("INSERT INTO qa_log(profile,job_id,question,input_type,options,answer,source,confidence,action,"
                  "created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (profile, job_id, question, input_type, json.dumps(options), answer, source, confidence, action,
                   self._now()))

    def list_qa(self, profile: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        if profile:
            return self._all("SELECT * FROM qa_log WHERE profile=? ORDER BY id DESC LIMIT ?", (profile, limit))
        return self._all("SELECT * FROM qa_log ORDER BY id DESC LIMIT ?", (limit,))

    # ---- runs ------------------------------------------------------------- #
    def log_run(self, profile: str, kind: str, status: str, detail: str = "") -> None:
        self._run("INSERT INTO run_log(profile,kind,day,status,detail,created_at) VALUES(?,?,?,?,?,?)",
                  (profile, kind, self.today(), status, detail[:2000], self._now()))

    def runs_today(self, profile: str) -> int:
        return self._all("SELECT COUNT(*) c FROM run_log WHERE profile=? AND day=?", (profile, self.today()))[0]["c"]

    def list_runs(self, limit: int = 50) -> list[dict[str, Any]]:
        return self._all("SELECT * FROM run_log ORDER BY id DESC LIMIT ?", (limit,))

    # ---- web UI: runs + stats --------------------------------------------- #
    def insert_run(self, rid: str, profile: str, kind: str, dry_run: bool, status: str) -> None:
        self._run("INSERT OR REPLACE INTO runs(id,profile,kind,dry_run,status,started_at) VALUES(?,?,?,?,?,?)",
                  (rid, profile, kind, int(dry_run), status, self._now()))

    def update_run(self, rid: str, status: str, detail: str = "", finished: bool = False) -> None:
        self._run("UPDATE runs SET status=?, detail=?, finished_at=COALESCE(?,finished_at) WHERE id=?",
                  (status, detail[:2000], self._now() if finished else None, rid))

    def list_run_rows(self, profile: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        if profile:
            return self._all("SELECT * FROM runs WHERE profile=? ORDER BY started_at DESC LIMIT ?", (profile, limit))
        return self._all("SELECT * FROM runs ORDER BY started_at DESC LIMIT ?", (limit,))

    def profile_stats(self, profile: str) -> dict[str, Any]:
        by = {r["status"]: r["c"] for r in self._all("SELECT status, COUNT(*) c FROM jobs WHERE profile=? GROUP BY status", (profile,))}
        reasons = self._all("SELECT reason, COUNT(*) c FROM jobs WHERE profile=? AND status='skipped' GROUP BY reason "
                            "ORDER BY c DESC LIMIT 8", (profile,))
        last = self._all("SELECT kind,status,detail,created_at FROM run_log WHERE profile=? ORDER BY id DESC LIMIT 1", (profile,))
        return {"applied_today": self.count_applied_today(profile), "applied_total": by.get("applied", 0),
                "queued": by.get("queued", 0), "skipped": by.get("skipped", 0), "failed": by.get("failed", 0),
                "needs_review": by.get("needs_review", 0), "skip_reasons": reasons, "last_run": last[0] if last else None}

    # ---- key/value (rotation index, circuit breaker state) ----------------- #
    def kv_get(self, key: str, default: str | None = None) -> str | None:
        rows = self._all("SELECT v FROM kv WHERE k=?", (key,))
        return rows[0]["v"] if rows else default

    def kv_set(self, key: str, value: str) -> None:
        self._run("INSERT OR REPLACE INTO kv(k,v) VALUES(?,?)", (key, value))

    def kv_incr(self, key: str) -> int:
        n = int(self.kv_get(key, "0") or 0)
        self.kv_set(key, str(n + 1))
        return n
