"""Dashboard endpoints: what the agent is doing, which jobs were skipped / failed and why, and everything that needs the user.

Registered from create_v1 (same token auth, rate limit and redaction as the rest of the API). Read-only except the explicit
retry / ignore buttons. Nothing here changes what the agent applies to or how fast.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query

from app.config import Settings
from app.db.repository import Repository
from app.logging_setup import redact
from app.runtime.activity import TRACKER
from app.runtime.reasons import LABELS, PHASES, label
from app.runtime.why import explain

PLATFORMS = ("naukri", "linkedin")
TYPE_GROUPS = {  # the feed's filter chips -> event types
    "profile": ["update"], "search": ["evaluated", "activity"], "apply": ["job", "run"], "questions": ["qa"],
    "early_access": [], "company_site": ["agent"], "ai": [], "gmail": [], "errors": [],
}
RANGE_DAYS = {"today": 1, "7d": 7, "30d": 30}
FACT_FIELDS = {"current ctc": "current_ctc", "expected ctc": "expected_ctc", "notice period": "notice_period", "date of birth": "date_of_birth",
               "dob": "date_of_birth", "work authorization": "work_authorization", "work authorisation": "work_authorization"}


def _since(rng: str, repo: Repository) -> str:
    days = RANGE_DAYS.get(rng, 1)
    start = datetime.now(repo.tz).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    return start.isoformat(timespec="seconds")


def _with_labels(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for r in rows:
        r["reason_label"] = label(r.get("reason_code") or "unknown")
    return rows


def register(prot: APIRouter, settings: Settings, repo: Repository, manager: Any, store: Any, scheduler: Any, need: Any, gmail_status: Any) -> None:
    def names(profile: str | None) -> list[str]:
        return [need(profile)] if profile else [p.name for p in settings.profiles]

    def why_for(name: str, platform: str) -> dict[str, Any]:
        return explain(settings, manager, name, platform, repo.platform_stats(name, platform))

    def now_for(name: str) -> dict[str, Any]:
        return {p: TRACKER.now(settings, manager, name, p, why_for(name, p)) for p in PLATFORMS}

    # ---- what is happening ------------------------------------------------------------------ #
    @prot.get("/profiles/{name}/now")
    async def now(name: str) -> dict:
        n = need(name)
        return {"profile": n, "now": now_for(n), "phases": PHASES}

    @prot.get("/activity")
    async def activity(profile: str | None = None, platform: Literal["naukri", "linkedin"] | None = None, type: str | None = None,
                       group: str | None = None, level: str | None = None, after: int = 0, before: int = 0, job_id: str | None = None,
                       limit: int = Query(100, ge=1, le=500)) -> list[dict]:
        """The persisted timeline, newest first (survives restarts). `group` is a feed filter chip; `type` an exact event type."""
        prof = need(profile) if profile else None
        rows = repo.list_activity(prof, platform, type if not group else None, level, after, before, job_id, limit * 4 if group else limit)
        if group:
            keep = set(TYPE_GROUPS.get(group, []))
            if group == "errors":
                rows = [r for r in rows if r["level"] in ("ERROR", "CRITICAL", "WARNING")]
            elif group == "ai":
                rows = [r for r in rows if "AI " in r["message"] or "Claude" in r["message"] or "LLM" in r["message"]]
            elif group == "gmail":
                rows = [r for r in rows if "mailbox" in r["message"].lower() or "gmail" in r["message"].lower() or "verification" in r["message"].lower()]
            elif group == "early_access":
                rows = [r for r in rows if "early" in r["message"].lower() or "interest" in r["message"].lower()]
            else:
                rows = [r for r in rows if r["type"] in keep]
            rows = rows[:limit]
        for r in rows:
            r["reason_label"] = label(r["reason_code"]) if r.get("reason_code") else ""
        return rows

    # ---- the job board ----------------------------------------------------------------------- #
    @prot.get("/jobs/board")
    async def board(profile: str | None = None, platform: Literal["naukri", "linkedin"] | None = None, tab: str | None = None,
                    reason_code: str | None = None, q: str = "", range: str = "", limit: int = Query(25, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
        prof = need(profile) if profile else None
        since = _since(range, repo) if range in RANGE_DAYS else None
        res = repo.search_jobs(prof, platform, tab, reason_code, q, since, limit, offset)
        return {"total": res["total"], "jobs": _with_labels(res["jobs"]), "counts": repo.board_counts(prof, platform, since),
                "limit": limit, "offset": offset}

    @prot.get("/jobs/{rid}/timeline")
    async def job_timeline(rid: int) -> dict:
        job = repo.job_by_rowid(rid)
        if job is None:
            raise HTTPException(404, "unknown job")
        _with_labels([job])
        rows = repo.list_activity(job["profile"], None, None, None, 0, 0, job["job_id"], 200)
        rows.reverse()  # oldest first reads as a story: found, decided, tried, outcome
        for r in rows:
            r["reason_label"] = label(r["reason_code"]) if r.get("reason_code") else ""
        pend = [{"id": p["id"], "question": p["question"], "options": p["options"], "status": p["status"]}
                for p in repo.list_pending(job["profile"], None, 500) if p["job_id"] == job["job_id"]]
        return {"job": job, "timeline": rows, "questions": pend, "next": _next_steps(job, pend)}

    @prot.post("/jobs/{rid}/retry")
    async def retry(rid: int) -> dict:
        job = repo.job_by_rowid(rid)
        if job is None:
            raise HTTPException(404, "unknown job")
        if job["status"] not in ("failed", "needs_review", "skipped", "external"):
            raise HTTPException(409, f"a job that is '{job['status']}' cannot be retried")
        if job["status"] == "skipped" and job["reason_code"] in ("already_applied", "duplicate"):
            raise HTTPException(409, "this job was already applied to")
        repo.set_job_status(job["profile"], job["job_id"], "queued", "re-queued by you", code="queued_for_apply")
        return {"requeued": True}

    @prot.post("/jobs/{rid}/ignore")
    async def ignore(rid: int) -> dict:
        job = repo.job_by_rowid(rid)
        if job is None:
            raise HTTPException(404, "unknown job")
        if job["status"] == "applied":
            raise HTTPException(409, "this job was already applied to")
        for p in repo.list_pending(job["profile"], "open"):
            if p["job_id"] == job["job_id"]:
                repo.resolve_pending(p["id"], "skipped")
        repo.set_job_status(job["profile"], job["job_id"], "skipped", "you chose to skip this job", code="user_skipped")
        return {"ignored": True}

    # ---- totals and trends ----------------------------------------------------------------- #
    @prot.get("/summary")
    async def summary(profile: str | None = None, platform: Literal["naukri", "linkedin"] | None = None,
                      range: Literal["today", "7d", "30d"] = "today") -> dict:
        prof = need(profile) if profile else None
        since = _since(range, repo)
        counts = repo.board_counts(prof, platform, since)
        days = RANGE_DAYS[range] if range != "today" else 7

        def top(status: str) -> list[dict[str, Any]]:
            rows = repo.reason_counts(status, prof, platform, since)
            return [{"code": r["code"], "label": label(r["code"]), "n": r["n"]} for r in rows]

        shared = repo._all("SELECT COUNT(*) c FROM jobs WHERE status='applied' AND updated_at>=? AND (reason LIKE '%early access%' OR reason LIKE '%interest%')"
                           + (" AND profile=?" if prof else "") + (" AND platform=?" if platform else ""),
                           (since, *([prof] if prof else []), *([platform] if platform else [])))[0]["c"]
        out: dict[str, Any] = {"range": range, "counts": counts, "skip_reasons": top("skipped"), "failure_reasons": top("failed"),
                               "review_reasons": top("needs_review") + top("needs_input"),
                               "applied_per_day": repo.applied_per_day(prof, platform, days), "early_access_shared": shared}
        out["claude"] = _claude(settings)
        return out

    # ---- everything that needs the user ------------------------------------------------------ #
    @prot.get("/attention")
    async def attention(profile: str | None = None) -> dict:
        items: list[dict[str, Any]] = []
        for n in names(profile):
            disp = (store.read(n) or {}).get("display_name") or n
            for q in repo.list_pending(n, "open", 50):
                items.append(_item("question", n, disp, q["platform"], "warn", f"Needs your answer: \"{q['question'][:140]}\"",
                                   f"{q['job_title'] or 'A job'} at {q['company'] or 'a company'} is waiting for this answer.",
                                   "Answer now", f"/questions?profile={n}", job=q["job_id"]))
            for p in PLATFORMS:
                run = manager.active_for(n, p)
                if run is not None and run.status == "needs_human":
                    items.append(_item("captcha", n, disp, p, "error", "A CAPTCHA or security check is waiting in the browser window",
                                       "Solve it in the open Chromium window; the agent carries on by itself.", "Open the browser window", "", count=1))
            gm = gmail_status(store.folder(n))
            mail_jobs = repo._all("SELECT COUNT(*) c FROM jobs WHERE profile=? AND reason_code IN ('gmail_not_connected','otp_required','email_verification_required') "
                                  "AND status IN ('needs_review','needs_input')", (n,))[0]["c"]
            if gm == "expired":
                items.append(_item("gmail", n, disp, "", "warn", "Your Gmail session expired",
                                   "The agent cannot read verification emails until you sign in again.", "Reconnect Gmail", f"/?connect_gmail={n}", count=mail_jobs or 1))
            elif mail_jobs and gm != "connected":
                items.append(_item("gmail", n, disp, "", "warn", f"{mail_jobs} job{'s' if mail_jobs != 1 else ''} need a verification email",
                                   "Connect Gmail (or add an app password) so the agent can read the code or link.", "Connect Gmail", f"/?connect_gmail={n}", count=mail_jobs))
            for fact, cnt in _missing_facts(repo, n):
                items.append(_item("profile_fact", n, disp, "", "warn", f"Missing {fact.replace('_', ' ')} blocked {cnt} job{'s' if cnt != 1 else ''}",
                                   "The agent never guesses this. Add it to your profile and those jobs can be retried.", "Fill it in",
                                   f"/users/{n}/edit?focus={fact}", count=cnt))
            cred = store.credentials_status(n)
            for plat, ok in (("naukri", cred["email_set"] and cred["password_set"]),):
                if not ok:
                    items.append(_item("login", n, disp, plat, "error", f"The Naukri login for {disp} is missing", "Without it nothing can run.", "Add the login", f"/users/{n}/edit"))
            logins = repo._all("SELECT platform, COUNT(*) c FROM jobs WHERE profile=? AND reason_code IN ('login_failed','session_expired') "
                               "AND status IN ('failed','needs_review') GROUP BY platform", (n,))
            for r in logins:
                items.append(_item("login", n, disp, r["platform"], "error", f"{r['c']} job{'s' if r['c'] != 1 else ''} failed because of a login problem",
                                   "The saved login may be wrong, expired or locked. Sign in again to check.", "Check the login", f"/users/{n}/edit", count=r["c"]))
            rev = repo._all("SELECT id, title, company, platform, reason, reason_code FROM jobs WHERE profile=? AND status='needs_review' "
                            "AND reason_code NOT IN ('gmail_not_connected','otp_required','email_verification_required','captcha') ORDER BY updated_at DESC LIMIT 5", (n,))
            total_rev = repo._all("SELECT COUNT(*) c FROM jobs WHERE profile=? AND status='needs_review'", (n,))[0]["c"]
            if total_rev:
                for r in rev:
                    items.append(_item("company_site", n, disp, r["platform"], "info", f"Finish by hand: {r['title'] or 'a job'} at {r['company'] or 'a company'}",
                                       f"{label(r['reason_code'])}: {redact(r['reason'] or '')[:160]}", "Open the job", f"/results?profile={n}&tab=waiting", job=str(r["id"])))
        ai = _ai_problem(settings)
        if ai:
            items.append(ai)
        order = {"error": 0, "warn": 1, "info": 2}
        items.sort(key=lambda i: order.get(i["level"], 3))
        return {"count": len(items), "blocking": sum(1 for i in items if i["level"] in ("error", "warn")), "items": items}


def _item(kind: str, profile: str, display: str, platform: str, level: str, title: str, text: str, action: str, link: str,
          count: int = 1, job: str = "") -> dict[str, Any]:
    return {"kind": kind, "profile": profile, "display_name": display, "platform": platform, "level": level, "title": redact(title),
            "text": redact(text), "action": action, "link": link, "count": count, "job": job}


def _missing_facts(repo: Repository, profile: str) -> list[tuple[str, int]]:
    rows = repo._all("SELECT detail, COUNT(*) c FROM jobs WHERE profile=? AND reason_code='missing_profile_fact' AND status IN ('needs_review','needs_input') GROUP BY detail", (profile,))
    return [(FACT_FIELDS.get((r["detail"] or "").lower(), (r["detail"] or "detail").replace(" ", "_")), r["c"]) for r in rows]


def _claude(settings: Settings) -> dict[str, Any] | None:
    from app.ai.claude_cli import status as claude_status
    if settings.llm.provider != "claude_cli" and "claude_cli" not in settings.llm.fallback_chain:
        return None
    return claude_status(settings.llm.claude_cli, settings.storage.data_dir, settings.schedule.timezone)


def _ai_problem(settings: Settings) -> dict[str, Any] | None:
    st = _claude(settings)
    if st is None:
        return None
    if st["mode"] == "missing":
        return _item("ai", "", "", "", "warn", "Claude is selected but not reachable",
                     "Install Claude Code and sign in, or start the bridge; until then the agent answers with its rules only.", "Open AI settings", "/settings")
    if st["daily_limit"] and st["used_today"] >= st["daily_limit"]:
        return _item("ai", "", "", "", "info", f"Claude daily limit reached ({st['used_today']}/{st['daily_limit']}): running on rules until it resets",
                     "Raise the daily limit in Settings if you want more AI help today.", "Open AI settings", "/settings")
    return None


def _next_steps(job: dict[str, Any], pending: list[dict[str, Any]]) -> list[str]:
    code, status = job.get("reason_code") or "unknown", job["status"]
    out: list[str] = []
    if any(p["status"] == "open" for p in pending):
        out.append("Answer the open question, and the job goes back in the queue.")
    if code in ("gmail_not_connected", "otp_required", "email_verification_required"):
        out.append("Connect Gmail (Edit user), then retry the job.")
    if code == "missing_profile_fact":
        out.append("Add the missing detail to your profile, then retry the job.")
    if code in ("login_failed", "session_expired"):
        out.append("Check the saved login (Edit user), then retry the job.")
    if code in ("low_match_score", "title_or_keyword_filter", "location_mismatch", "salary_below_min", "experience_mismatch", "company_excluded"):
        out.append("Change your preferences if you want jobs like this; saved changes apply at once. Retry puts it back in the queue anyway.")
    if status in ("failed", "needs_review") and not out:
        out.append("Open the job and finish it by hand, or retry it.")
    return out + ([] if status == "applied" else ["Use Ignore if you never want this job."])


__all__ = ["register", "LABELS"]
