"""Job matching: hard filters -> fast rule score -> LLM score for borderline cases only."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from app.ai.provider import LLMProvider, extract_json
from app.config import ProfileData, SearchCfg
from app.errors import LLMError
from app.jobs import JobPosting
from app.util import contains_term, norm

log = logging.getLogger(__name__)

# Minimal alias table so "Bangalore" matches "Bengaluru" etc.
_ALIASES = {
    "bangalore": "bengaluru", "bengaluru": "bengaluru", "gurgaon": "gurugram", "gurugram": "gurugram",
    "bombay": "mumbai", "mumbai": "mumbai", "madras": "chennai", "chennai": "chennai",
    "delhi": "delhi ncr", "new delhi": "delhi ncr", "noida": "delhi ncr", "delhi ncr": "delhi ncr",
}
_REMOTE = ("remote", "work from home", "wfh")


def _canon_loc(s: str) -> str:
    n = norm(s)
    return _ALIASES.get(n, n)


def _loc_tokens(location: str) -> set[str]:
    return {_canon_loc(p) for p in location.replace("/", ",").replace("|", ",").split(",") if p.strip()}


def location_matches(job_location: str, wanted: set[str]) -> bool:
    """True when the job's place is one of the wanted cities. Job sites decorate places: 'Hyderabad (On-site)', 'Pune City', 'Greater Bengaluru Area',
    'Bengaluru East (Hybrid)', 'Hyderabad, Telangana, India': the wanted city only has to appear as a whole word once the decoration is ignored."""
    if _loc_tokens(job_location) & wanted:
        return True
    plain = norm(re.sub(r"\([^)]*\)", " ", job_location))  # drop "(On-site)", "(Hybrid)", "(Remote)"
    names = set(wanted) | {alias for alias, canon in _ALIASES.items() if canon in wanted}
    return any(contains_term(plain, name) for name in names if name)


@dataclass
class MatchResult:
    score: float
    rule_score: float
    llm_score: float | None = None
    passed: bool = False
    reject_reason: str = ""
    reasons: list[str] = field(default_factory=list)


class Matcher:
    def __init__(self, llm: LLMProvider | None = None, context: str = "") -> None:
        self.llm, self.context = llm, context

    @staticmethod
    def preference_conflict(job: JobPosting, cfg: SearchCfg) -> str:
        """Only the user's own exclusion rules (companies, keywords): used to drop an already-queued job after the user changed them mid-run."""
        text, comp = norm(f"{job.title} {job.description}"), norm(job.company)
        black = [norm(c) for c in cfg.company_blacklist]
        white = [norm(c) for c in cfg.company_whitelist]
        if comp and any(b and (contains_term(comp, b) or contains_term(b, comp)) for b in black):
            return f"company blacklisted ({job.company})"
        if cfg.whitelist_only and white and comp and not any(contains_term(comp, w) or contains_term(w, comp) for w in white):
            return "company not in whitelist"
        for kw in cfg.exclude_keywords:
            if contains_term(text, norm(kw)):
                return f"exclude keyword '{kw}'"
        return ""

    # ---- hard filters ------------------------------------------------------ #
    def hard_filters(self, job: JobPosting, data: ProfileData, cfg: SearchCfg) -> str:
        """Return a rejection reason, or '' if the job passes every filter."""
        text = norm(f"{job.title} {job.description}")
        comp = norm(job.company)
        black = [norm(c) for c in cfg.company_blacklist]
        white = [norm(c) for c in cfg.company_whitelist]

        if job.external_apply and not cfg.apply_on_company_site:
            return "apply-on-company-site"
        if job.already_applied:
            return "already applied on Naukri"
        if comp and any(b and (contains_term(comp, b) or contains_term(b, comp)) for b in black):
            return f"company blacklisted ({job.company})"
        if cfg.whitelist_only and white and not any(contains_term(comp, w) or contains_term(w, comp) for w in white if comp):
            return "company not in whitelist"
        for kw in cfg.exclude_keywords:
            if contains_term(text, norm(kw)):
                return f"exclude keyword '{kw}'"
        if cfg.include_keywords and not any(contains_term(text, norm(k)) for k in cfg.include_keywords):
            return "no include keyword present"

        if job.posted_hours is not None:
            limit_h = cfg.freshness_hours if cfg.freshness_hours else (cfg.freshness_days * 24 if cfg.freshness_days else None)
            if limit_h and job.posted_hours > limit_h:
                return f"older than freshness window ({job.posted_text})"

        if job.exp_min is not None and cfg.experience_max is not None and job.exp_min > cfg.experience_max:
            return f"requires {job.exp_min}+ yrs (> max {cfg.experience_max})"
        if job.exp_max is not None and cfg.experience_min is not None and job.exp_max < cfg.experience_min:
            return f"max {job.exp_max} yrs (< min {cfg.experience_min})"
        if job.exp_min is not None and cfg.experience_max is None and job.exp_min > data.total_experience_years + 2:
            return f"requires {job.exp_min}+ yrs, you have {data.total_experience_years}"

        if cfg.salary_min_lpa and job.salary_max_lpa is not None and job.salary_max_lpa < cfg.salary_min_lpa:
            return f"salary {job.salary_max_lpa} LPA below minimum {cfg.salary_min_lpa}"
        if cfg.salary_max_lpa and job.salary_min_lpa is not None and job.salary_min_lpa > cfg.salary_max_lpa:
            return f"salary {job.salary_min_lpa} LPA above maximum {cfg.salary_max_lpa}"

        wanted = {_canon_loc(x) for x in [*cfg.locations, *data.preferred_locations, data.location] if x}
        if job.location and wanted and not any(r in job.location.lower() for r in _REMOTE):
            if not location_matches(job.location, wanted):
                return f"location mismatch ({job.location})"

        if cfg.job_type and job.employment_type:
            et = norm(job.employment_type)
            if not any(contains_term(et, norm(t)) for t in cfg.job_type):
                return f"job type '{job.employment_type}' not in {cfg.job_type}"
        return ""

    # ---- rule-based score (0-100) ------------------------------------------ #
    def rule_score(self, job: JobPosting, data: ProfileData, cfg: SearchCfg) -> tuple[float, list[str]]:
        reasons: list[str] = []
        mine = {norm(s.name) for s in data.skills} | {norm(s) for s in cfg.skills}
        mine.discard("")
        text = norm(f"{job.title} {job.description}")

        listed = {norm(s) for s in job.skills if norm(s)}
        if listed:
            matched = {s for s in listed if s in mine or any(contains_term(s, m) or contains_term(m, s) for m in mine)}
            skill = len(matched) / len(listed)
            reasons.append(f"skills {len(matched)}/{len(listed)}")
        else:
            found = {m for m in mine if contains_term(text, m)}
            skill = min(1.0, len(found) / 4)
            reasons.append(f"skills in text: {len(found)}")

        title_n = norm(job.title)
        kws = [norm(k) for k in cfg.keywords] or [norm(data.current_role)]
        title = 0.0
        for k in kws:
            toks = k.split()
            if toks:
                title = max(title, sum(1 for t in toks if contains_term(title_n, t)) / len(toks))
        reasons.append(f"title {title:.0%}")

        cand = data.total_experience_years
        if job.exp_min is None and job.exp_max is None:
            exp = 0.7
        else:
            lo, hi = job.exp_min or 0, job.exp_max if job.exp_max is not None else 99
            exp = 1.0 if lo <= cand <= hi else 0.8 if cand > hi else max(0.0, 1 - (lo - cand) / 3)
        reasons.append(f"experience {exp:.0%}")

        wanted = {_canon_loc(x) for x in [*cfg.locations, *data.preferred_locations, data.location] if x}
        if not job.location:
            loc = 0.6
        elif any(r in job.location.lower() for r in _REMOTE) or location_matches(job.location, wanted):
            loc = 1.0
        else:
            loc = 0.2
        score = 100 * (0.55 * skill + 0.15 * title + 0.20 * exp + 0.10 * loc)

        comp = norm(job.company)
        if comp and any(norm(w) and (contains_term(comp, norm(w)) or contains_term(norm(w), comp)) for w in cfg.company_whitelist):
            score += 10
            reasons.append("preferred company +10")
        # Pay: judged against THIS candidate's own expectation (a fixed LPA scale would suit one profession only).
        ref = data.expected_ctc_lpa or data.current_ctc_lpa
        if job.salary_max_lpa is not None and ref:
            ratio = job.salary_max_lpa / ref
            bonus = 8 if ratio >= 1.5 else 5 if ratio >= 1.25 else 2 if ratio >= 1.0 else 0
            if bonus:
                score += bonus
                reasons.append(f"pay {job.salary_max_lpa:g} LPA vs your {ref:g} +{bonus}")
        return min(100.0, round(score, 1)), reasons

    # ---- LLM score for borderline cases ------------------------------------ #
    async def llm_score(self, job: JobPosting, data: ProfileData) -> float | None:
        if self.llm is None:
            return None
        system = ("You are a strict recruiter assistant. Rate how well the job fits the candidate from 0 to 100, "
                  "using only the information given. Reply with JSON: {\"score\": number, \"reason\": string}."
                  + (f"\n\nSTANDING POLICY (use it when judging fit):\n{self.context}" if self.context else ""))
        prompt = (f"CANDIDATE:\n{data.llm_context()}\n\nCANDIDATE'S OWN PREFERENCES (notes): {data.notes or 'none'}\n\nJOB:\nTitle: {job.title}\nCompany: {job.company}\n"
                  f"Location: {job.location}\nExperience: {job.experience_text}\nSkills: {', '.join(job.skills)}\n"
                  f"Description: {job.description[:3000]}")
        try:
            obj = extract_json(await self.llm.complete(system, prompt, json_mode=True, max_tokens=200))
            return max(0.0, min(100.0, float(obj["score"])))
        except (LLMError, KeyError, TypeError, ValueError) as e:
            log.warning("LLM scoring unavailable (%s); using rule score only", type(e).__name__)
            return None

    # ---- orchestration ----------------------------------------------------- #
    async def evaluate(self, job: JobPosting, data: ProfileData, cfg: SearchCfg) -> MatchResult:
        rule, reasons = self.rule_score(job, data, cfg)
        reject = self.hard_filters(job, data, cfg)
        if reject:
            return MatchResult(score=rule, rule_score=rule, passed=False, reject_reason=reject, reasons=reasons)

        lo, hi = cfg.min_match_score - cfg.borderline_margin, cfg.min_match_score + cfg.borderline_margin
        final, llm = rule, None
        if lo <= rule < hi:  # borderline: ask the LLM
            llm = await self.llm_score(job, data)
            if llm is not None:
                final = round(0.4 * rule + 0.6 * llm, 1)
                reasons.append(f"llm {llm:.0f}")
        passed = final >= cfg.min_match_score
        return MatchResult(score=final, rule_score=rule, llm_score=llm, passed=passed,
                           reject_reason="" if passed else f"score {final} < {cfg.min_match_score}", reasons=reasons)
