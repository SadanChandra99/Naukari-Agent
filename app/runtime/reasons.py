"""Machine-readable reason codes for every job that is not (yet) applied, derived from the free-text reason the pipeline records.

One place knows the vocabulary, so every call site (Naukri, LinkedIn, company-site agent) is covered without each one
inventing its own labels. Unknown text maps to "unknown" and is kept verbatim in the job's detail: a guess is never shown as a fact.
"""
from __future__ import annotations

import re

# code -> short label for the UI chip (plain language, no jargon)
LABELS: dict[str, str] = {
    # skipped
    "low_match_score": "Low match", "title_or_keyword_filter": "Keyword filter", "company_excluded": "Company excluded",
    "company_not_listed": "Not a chosen company", "location_mismatch": "Location", "salary_below_min": "Salary too low",
    "salary_above_max": "Salary above range", "experience_mismatch": "Experience", "already_applied": "Already applied",
    "duplicate": "Duplicate", "posted_too_old": "Too old", "daily_limit_reached": "Daily limit", "outside_active_hours": "Outside hours",
    "external_site_disabled": "Company site off", "job_type_mismatch": "Job type", "preferences_changed": "Preferences changed",
    "user_skipped": "You skipped it", "site_excluded": "Site excluded", "no_apply_button": "No apply button",
    "no_longer_accepting": "Closed", "easy_apply_disabled": "Easy Apply off", "not_applied_by_agent": "Not applied",
    # failed
    "page_load_failed": "Page did not load", "apply_button_missing": "Apply button missing", "upload_failed": "Upload failed",
    "validation_error": "Form rejected answers", "site_blocked_automation": "Site blocked the agent", "login_failed": "Login failed",
    "session_expired": "Session expired", "timeout": "Timed out", "no_confirmation": "No confirmation", "too_many_steps": "Too many steps",
    "company_site_problem": "Company site problem", "unexpected_error": "Unexpected error", "form_not_opened": "Form did not open",
    # needs review / input
    "captcha": "CAPTCHA", "otp_required": "Code needed", "email_verification_required": "Email check", "gmail_not_connected": "Gmail not connected",
    "missing_required_answer": "Needs your answer", "missing_profile_fact": "Missing detail", "account_creation_disabled": "Sign-up off",
    "form_too_long": "Form too long", "unclear_form": "Unclear form", "needs_manual_finish": "Finish by hand",
    # waiting / ok
    "queued_for_apply": "Waiting to apply", "applied": "Applied", "company_site_pending": "Company site", "unknown": "Other",
}

# (regex on the lower-cased reason, code). Order matters: first match wins. Patterns mirror the exact strings the pipeline writes.
_RULES: list[tuple[str, str]] = [
    (r"you chose to skip", "user_skipped"),
    (r"already (applied|shared)|interest already shared", "already_applied"),
    (r"company blacklisted|excluded compan|skipped by your settings", "company_excluded"),
    (r"company not in whitelist", "company_not_listed"),
    (r"exclude keyword|no include keyword", "title_or_keyword_filter"),
    (r"older than freshness", "posted_too_old"),
    (r"salary .* below", "salary_below_min"), (r"salary .* above", "salary_above_max"),
    (r"requires .*yrs|max .* yrs", "experience_mismatch"),
    (r"location mismatch", "location_mismatch"), (r"job type", "job_type_mismatch"),
    (r"^score |score \d", "low_match_score"),
    (r"daily limit|limit reached", "daily_limit_reached"),
    (r"outside .*(active )?hours", "outside_active_hours"),
    (r"apply-on-company-site|apply on company site|applying on company sites is switched off", "external_site_disabled"),
    (r"easy apply is switched off", "easy_apply_disabled"),
    (r"no longer accepting", "no_longer_accepting"),
    (r"no apply button|no apply/share", "no_apply_button"),
    (r"captcha|security check|are you a human", "captcha"),
    (r"gmail (is )?not connected|connect gmail", "gmail_not_connected"),
    (r"did not (accept|arrive)|verification (code|email)|\botp\b|one-time", "otp_required"),
    (r"email verification|verify your email|verification link|wants the email .* verified|enter the code|check that inbox", "email_verification_required"),
    (r"waiting for your answer|could not answer required|needs your (input|answer)|stuck on question", "missing_required_answer"),
    (r"account creation|sign-?up (is )?(off|disabled)|accounts? (is |are )?(switched )?off", "account_creation_disabled"),
    (r"too many fields|form too long|more than \d+ fields", "form_too_long"),
    (r"exceeded max steps|needed more than \d+ steps|too many steps|after \d+ steps", "too_many_steps"),
    (r"unclear|no form fields|could not find a form|layout", "unclear_form"),
    (r"apply button (not found|stayed)|stayed on linkedin", "apply_button_missing"),
    (r"form did not open", "form_not_opened"),
    (r"no confirmation|showed no confirmation", "no_confirmation"),
    (r"would not accept|rejected|validation", "validation_error"),
    (r"upload", "upload_failed"),
    (r"blocked|403|429|automation", "site_blocked_automation"),
    (r"payment|bank|government id", "unclear_form"),
    (r"refused the automated|refuses automated", "site_blocked_automation"),
    (r"could not sign in|login|sign.?in failed|wrong password", "login_failed"),
    (r"session expired|logged out", "session_expired"),
    (r"company site (problem|error)", "company_site_problem"),
    (r"timed out|timeout", "timeout"),
    (r"page (did not load|failed)|unloadable|error loading", "page_load_failed"),
]
_COMPILED = [(re.compile(p), c) for p, c in _RULES]
_FACT_RX = re.compile(r"(?:missing|need(?:s)?|no)\s+(?:your\s+)?(current ctc|expected ctc|notice period|date of birth|dob|work authori[sz]ation)")


def classify(status: str, reason: str) -> tuple[str, str]:
    """(code, detail) for a job status + free-text reason. `detail` is the raw text when the mapping is not certain."""
    text = (reason or "").strip()
    changed = "(your preferences changed)" in text.lower()
    if changed:  # the underlying reason is what matters; the suffix only says it was re-checked after the user saved new preferences
        text = re.sub(r"\s*\(your preferences changed\)", "", text, flags=re.I).strip()
    low = text.lower()
    if changed and not low:
        return "preferences_changed", ""
    if status == "applied":
        return "applied", ""
    if status == "queued":
        return "queued_for_apply", ""
    if status == "external" and not low:
        return "company_site_pending", ""
    if status == "needs_review" and not low:
        return "needs_manual_finish", ""
    if (m := _FACT_RX.search(low)):
        return "missing_profile_fact", m.group(1)
    for rx, code in _COMPILED:
        if rx.search(low):
            return code, text[:300] if code in ("missing_required_answer", "company_site_problem", "validation_error") else ""
    if status == "needs_review":
        return "needs_manual_finish", text[:300]
    if status == "needs_input":
        return "missing_required_answer", text[:300]
    if status == "external":
        return "company_site_pending", text[:300]
    if status == "failed":
        return "unexpected_error", text[:300]
    return "unknown", text[:300]


def label(code: str) -> str:
    return LABELS.get(code, LABELS["unknown"])


# phases of "what the agent is doing right now" (ActivityTracker). Order is the display grouping, not a pipeline order.
PHASES: dict[str, str] = {
    "idle": "Idle", "waiting_next_round": "Waiting for the next round", "profile_refresh": "Refreshing the profile",
    "searching": "Searching for jobs", "evaluating": "Checking jobs against your preferences", "applying": "Applying",
    "answering_questions": "Answering screening questions", "company_site_apply": "Applying on a company site",
    "early_access_interest": "Sharing interest in early-access jobs", "nvites": "Checking recruiter invitations",
    "verifying_applied": "Checking what was applied", "paused": "Paused", "blocked": "Paused for safety",
    "outside_active_hours": "Outside active hours", "needs_you": "Waiting for you",
}
