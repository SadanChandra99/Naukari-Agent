"""Turn a market scan + the user's own CV facts into a visibility plan: key skills, headline, summary, search titles.

Hard rule: the plan may only use what is TRUE about the user (their profile_data.yaml, i.e. their CV). Market demand decides
the ORDER and EMPHASIS of the user's real skills; skills the market wants but the user does not have are reported as gaps
and are never written into the headline, summary or key skills. Optional LLM polish is rejected if it leaks a gap skill or
a number that is not in the facts.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from app.ai.provider import LLMProvider, extract_json
from app.config import ProfileData
from app.errors import ConfigError, LLMError
from app.optimizer.market import MarketStats
from app.util import clean_job_title, contains_term, norm

log = logging.getLogger(__name__)
HEADLINE_MAX, SUMMARY_MAX, KEY_SKILLS_MAX = 250, 1000, 30
PLAN_FILE = "visibility_plan.json"
_GENERIC = {"and", "the", "for", "with", "senior", "junior", "lead", "sr", "jr", "of", "in", "to", "associate", "head", "i", "ii", "iii"}


def _match(market_skill: str, data: ProfileData) -> str | None:
    """The user's own spelling of a market skill ('REST API' <-> 'RESTful APIs' style containment), or None."""
    m = norm(market_skill)
    for s in data.skills:
        n = norm(s.name)
        if n == m or (len(m) > 2 and len(n) > 2 and (contains_term(n, m) or contains_term(m, n))):
            return s.name
    return None


def _words(titles: list[str]) -> set[str]:
    return {w for t in titles for w in norm(t).split() if len(w) > 2 and w not in _GENERIC}


def _years(data: ProfileData) -> int:
    return int(data.total_experience_years)


def _headline(data: ProfileData, skills: list[str]) -> str:
    title = data.current_role or (data.target_roles[0] if data.target_roles else "")
    if not title:
        return ""
    extra = next((t for t in data.target_roles if norm(t) != norm(title)), "")
    head = [title + (f" / {extra}" if extra else "")]
    if _years(data) >= 1:
        head.append(f"{_years(data)}+ Years Experience")
    tail = [data.location] if data.location else []
    chosen: list[str] = []
    for s in skills:  # as many real skills as fit
        trial = " | ".join([*head, ", ".join([*chosen, s]), *tail])
        if len(trial) > HEADLINE_MAX:
            break
        chosen.append(s)
    return " | ".join([*head, *([", ".join(chosen)] if chosen else []), *tail])[:HEADLINE_MAX]


def _summary(data: ProfileData, skills: list[str]) -> str:
    title = data.current_role or (data.target_roles[0] if data.target_roles else "")
    if not title:
        return ""
    s1 = f"{title} with {_years(data)}+ years of experience" if _years(data) >= 1 else title
    if data.current_company:
        s1 += f", currently at {data.current_company}"
    parts = [s1 + "."]
    if skills:
        parts.append(f"Skilled in {', '.join(skills[:10])}.")
    if data.education:
        e = data.education[0]
        parts.append(f"{e.degree}" + (f" in {e.field}" if e.field else "") + (f", {e.institution}" if e.institution else "") + ".")
    roles = data.target_roles[:3]
    where = ", ".join(dict.fromkeys(x for x in [*data.preferred_locations, data.location] if x))
    if roles:
        parts.append(f"Open to {', '.join(roles)} roles" + (f" in {where}" if where else "") + ".")
    text = " ".join(parts)
    return text if len(text) <= SUMMARY_MAX else text[:SUMMARY_MAX].rsplit(" ", 1)[0]


def build_plan(data: ProfileData, stats: MarketStats, current_keywords: list[str] | None = None) -> dict[str, Any]:
    top = stats.skills.most_common(40)
    n = stats.jobs_scanned or 1
    featured, gaps, seen = [], [], set()
    for name, cnt in top:
        mine = _match(name, data)
        if mine and norm(mine) not in seen:
            seen.add(norm(mine))
            featured.append({"skill": mine, "market_name": name, "share": round(cnt / n, 2)})
        elif not mine and cnt / n >= 0.15:
            gaps.append({"skill": name, "share": round(cnt / n, 2)})
    rest = [s.name for s in sorted(data.skills, key=lambda s: -(s.years or 0)) if norm(s.name) not in seen]
    key_skills = ([f["skill"] for f in featured] + rest)[:KEY_SKILLS_MAX]
    t20 = top[:20]
    total = sum(c for _, c in t20)
    covered = sum(c for nm, c in t20 if _match(nm, data))
    coverage = round(100 * covered / total) if total else 0

    mine_words = _words([data.current_role, *data.target_roles, *(current_keywords or [])])
    have_kw = {norm(k) for k in (current_keywords or [])}
    suggest = [t for t, _ in stats.titles.most_common(12)
               if norm(t) not in have_kw and (set(norm(t).split()) & mine_words) and 3 < len(t) <= 60][:4]

    notes = []
    if not stats.jobs_scanned:
        notes.append("No listings were found for your titles/cities, so skill demand could not be measured. Check the job titles in Preferences.")
    if not data.skills:
        notes.append("Your profile lists no skills yet; add them (from your CV) so recruiters can match you.")
    if not (data.current_role or data.target_roles):
        notes.append("Add a current role or target job titles so a headline can be written.")
    if gaps:
        notes.append("Skills marked 'in demand, not on your CV' are NOT added anywhere. Add one yourself only if you really have it.")
    return {"profile": data.name, "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "market": stats.to_dict(), "coverage_pct": coverage, "featured_skills": featured, "gaps": gaps[:12],
            "key_skills": key_skills, "headline": _headline(data, key_skills), "summary": _summary(data, key_skills),
            "search_keywords": suggest, "notes": notes, "llm_polished": False}


# ---------------------------------------------------------------------------------------------------- optional LLM polish
def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", text))


def safe_text(candidate: str, base: str, gaps: list[str], limit: int) -> bool:
    """A polished text is accepted only if it adds no skill the user lacks and no number that is not in the facts."""
    if not candidate or len(candidate) > limit:
        return False
    cn = norm(candidate)
    if any(contains_term(cn, norm(g)) for g in gaps):
        return False
    return _numbers(candidate) <= _numbers(base)


async def polish(plan: dict[str, Any], data: ProfileData, llm: LLMProvider) -> dict[str, Any]:
    gaps = [g["skill"] for g in plan["gaps"]]
    facts = {"role": data.current_role, "target_roles": data.target_roles, "years": _years(data), "company": data.current_company,
             "skills": plan["key_skills"][:12], "location": data.location, "education": [e.model_dump() for e in data.education[:1]]}
    system = ("You write Naukri profile text. Use ONLY the facts given: never add a skill, employer, number, tool or claim that is not "
              "in them. Make it natural and keyword-rich for recruiter search. Reply with JSON: {\"headline\": str, \"summary\": str}.")
    try:
        obj = extract_json(await llm.complete(system, f"FACTS: {json.dumps(facts)}\nHeadline max {HEADLINE_MAX} chars, summary max {SUMMARY_MAX}.",
                                             json_mode=True, max_tokens=500))
    except (LLMError, ValueError) as e:
        log.info("visibility polish skipped: %s", e)
        return plan
    out = dict(plan)
    base = plan["headline"] + " " + plan["summary"]
    h, s = str(obj.get("headline") or "").strip(), str(obj.get("summary") or "").strip()
    if safe_text(h, base, gaps, HEADLINE_MAX) and plan["headline"]:
        out["headline"], out["llm_polished"] = h, True
    if safe_text(s, base, gaps, SUMMARY_MAX) and plan["summary"]:
        out["summary"], out["llm_polished"] = s, True
    return out


# ---------------------------------------------------------------------------------------------------- storage / apply
def save_plan(folder: Path, plan: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / PLAN_FILE).write_text(json.dumps(plan, indent=2, ensure_ascii=False), encoding="utf-8")


def load_plan(folder: Path) -> dict[str, Any] | None:
    f = folder / PLAN_FILE
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None
    except (OSError, ValueError):
        return None


def apply_plan(folder: Path, data: ProfileData, *, headline: str | None = None, summary: str | None = None,
               skills: list[str] | None = None, keywords: list[str] | None = None) -> dict[str, Any]:
    """Write the user's chosen text into overrides.yaml so the next profile update puts it on Naukri.
    Skills must already be on the user's profile (truthfulness); everything is length-checked."""
    if headline is not None and not 0 < len(headline.strip()) <= HEADLINE_MAX:
        raise ConfigError(f"headline must be 1-{HEADLINE_MAX} characters")
    if summary is not None and not 0 < len(summary.strip()) <= SUMMARY_MAX:
        raise ConfigError(f"summary must be 1-{SUMMARY_MAX} characters")
    mine = {norm(s.name) for s in data.skills}
    bad = [s for s in (skills or []) if norm(s) not in mine]
    if bad:
        raise ConfigError(f"refusing skills that are not on your profile: {', '.join(bad)}")
    ovp = folder / "overrides.yaml"
    ov = (yaml.safe_load(ovp.read_text(encoding="utf-8")) or {}) if ovp.exists() else {}
    pu = ov.setdefault("profile_update", {})
    actions = pu.setdefault("actions", {})
    changed: list[str] = []
    if headline:
        pu["headline_variants"], actions["edit_headline"] = [headline.strip()], True
        changed.append("headline")
    if summary:
        pu["summary_variants"], actions["update_summary"] = [summary.strip()], True
        changed.append("summary")
    if skills:
        pu["skills_to_add"], actions["add_skills"] = list(dict.fromkeys(skills))[:KEY_SKILLS_MAX], True
        changed.append("skills")
    if keywords:
        s = ov.setdefault("search", {})
        s["keywords"] = list(dict.fromkeys([*(s.get("keywords") or []), *filter(None, (clean_job_title(k) for k in keywords))]))[:15]
        changed.append("keywords")
    ovp.write_text(yaml.safe_dump(ov, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return {"applied": changed}
