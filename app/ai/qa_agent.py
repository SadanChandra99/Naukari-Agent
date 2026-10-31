"""Screening-question answering: custom answers -> rules -> cache -> LLM -> unanswerable policy.

Truthfulness rules: rules only emit values that exist in profile_data.yaml; the LLM is told to answer only
from that data and to report `answerable=false` otherwise; low-confidence answers go through the policy.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Callable, Literal

from app.ai.provider import LLMProvider, extract_json
from app.config import ProfileData, QACfg
from app.db.repository import Repository
from app.errors import LLMError
from app.jobs import JobPosting
from app.util import norm

log = logging.getLogger(__name__)

InputType = Literal["radio", "checkbox", "dropdown", "text", "number", "textarea"]
OPTION_TYPES = ("radio", "checkbox", "dropdown")


@dataclass
class Question:
    text: str
    input_type: str = "text"
    options: list[str] = field(default_factory=list)


@dataclass
class Answer:
    value: str | None
    source: str  # custom | rule | cache | llm | default | none
    confidence: float = 0.0
    action: Literal["answer", "skip_job", "pause"] = "answer"


# --------------------------------------------------------------------------- #
# Option picking helpers
# --------------------------------------------------------------------------- #
def pick_option(value: str, options: list[str]) -> str | None:
    """Map a free-form answer to one of the offered options (exact -> token subset)."""
    nv = norm(value)
    if not nv:
        return None
    for o in options:
        if norm(o) == nv:
            return o
    vt = set(nv.split())
    for o in options:
        ot = set(norm(o).split())
        if ot and (vt <= ot or ot <= vt):
            return o
    return None


def pick_yes_no(flag: bool, options: list[str]) -> str | None:
    want = "yes" if flag else "no"
    for o in options:
        if norm(o).split()[:1] == [want]:
            return o
    return pick_option(want, options)


_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:-|to|–)\s*(\d+(?:\.\d+)?)")
_NUM = re.compile(r"\d+(?:\.\d+)?")


def pick_numeric_option(value: float, options: list[str]) -> str | None:
    """Pick the option whose range/threshold contains `value` ('2-3 years', '5+', 'less than 1', '8')."""
    for o in options:
        t = o.lower().replace(",", "")
        if m := _RANGE.search(t):
            if float(m[1]) <= value <= float(m[2]):
                return o
        elif re.search(r"(less than|below|under|<)", t) and (n := _NUM.search(t)):
            if value < float(n[0]):
                return o
        elif re.search(r"(\+|more than|above|over|>|at least)", t) and (n := _NUM.search(t)):
            if value >= float(n[0]):
                return o
        elif n := _NUM.fullmatch(t.strip().split()[0] if t.strip() else ""):
            if abs(float(n[0]) - value) < 0.5:
                return o
    return None


def _option_days(o: str) -> float:
    t = o.lower()
    n = _NUM.search(t)
    if any(w in t for w in ("immediate", "serving", "currently serving")):
        base = 0.0
    elif not n:
        return 0.0
    else:
        base = float(n[0]) * (30 if "month" in t else 7 if "week" in t else 1)
    return base + 1 if any(w in t for w in ("more than", "above", "over", "+")) else base


def pick_notice_option(days: int, options: list[str]) -> str | None:
    """Smallest option whose duration >= days (bucket rounding up), else the largest option."""
    if not options:
        return None
    ranked = sorted(options, key=_option_days)
    for o in ranked:
        if _option_days(o) >= days:
            return o
    return ranked[-1]


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #
@dataclass
class Raw:
    kind: Literal["days", "lpa", "years", "bool", "text"]
    value: float | bool | str
    yes_no_question: bool = False


_YN_START = re.compile(r"^\s*(do|have|are|can|did|will|would|is)\s+you\b", re.I)


def _skill_in_question(q: str, data: ProfileData) -> tuple[str, float] | None:
    qn = norm(q)
    for s in sorted(data.skills, key=lambda s: -len(s.name)):
        if f" {norm(s.name)} " in f" {qn} ":
            return s.name, s.years
    return None


def _r_notice(q: str, d: ProfileData) -> Raw | None:
    if re.search(r"currently serving|are you serving", q, re.I):
        return Raw("bool", d.serving_notice)
    if re.search(r"notice\s*period|joining time|how soon .*join|when can you join|available to join|"
                 r"earliest .*join|days .*join", q, re.I):
        return Raw("days", d.notice_period_days)
    return None


EXPECTED_CTC_RX = r"expected\s+(ctc|salary|compensation|annual)|ctc\s+expect|salary\s+expectation|expected\s+lpa"
CURRENT_CTC_RX = r"current\s+(ctc|salary|compensation|annual|lpa)|present\s+(ctc|salary)|ctc\s+current"


def _r_expected_ctc(q: str, d: ProfileData) -> Raw | None:
    if re.search(EXPECTED_CTC_RX, q, re.I):
        return Raw("lpa", d.expected_ctc_lpa)
    return None


def _r_current_ctc(q: str, d: ProfileData) -> Raw | None:
    if re.search(CURRENT_CTC_RX, q, re.I):
        return Raw("lpa", d.current_ctc_lpa)
    return None


def _r_relocate(q: str, d: ProfileData) -> Raw | None:
    if re.search(r"relocat", q, re.I):
        return Raw("bool", d.willing_to_relocate)
    return None


def _r_skill_exp(q: str, d: ProfileData) -> Raw | None:
    if not re.search(r"experience|years|\byrs?\b|exp\b|proficien|worked|familiar|knowledge|skilled", q, re.I):
        return None
    hit = _skill_in_question(q, d)
    if not hit:
        return None
    _, years = hit
    if _YN_START.match(q) and not re.search(r"how many|years of", q, re.I):
        return Raw("bool", years > 0, yes_no_question=True)
    return Raw("years", years)


def _r_total_exp(q: str, d: ProfileData) -> Raw | None:
    if re.search(r"total\s+(work\s+)?experience|overall\s+experience|years of (total |overall |work |relevant |professional )?"
                 r"experience|how many years|total years|work experience|relevant experience", q, re.I):
        return Raw("years", d.total_experience_years)
    return None


def _r_pref_location(q: str, d: ProfileData) -> Raw | None:
    if re.search(r"preferred\s+(work\s+)?(location|city)|prefer.*(location|city)|which (location|city)", q, re.I):
        return Raw("text", ", ".join([d.location, *[x for x in d.preferred_locations if x != d.location]]))
    return None


def _r_location(q: str, d: ProfileData) -> Raw | None:
    if re.search(r"current\s+(city|location)|where are you (currently )?(located|based)|city .*reside|"
                 r"currently (located|residing|based)|your location", q, re.I):
        return Raw("text", d.location)
    return None


def _r_company(q: str, d: ProfileData) -> Raw | None:
    if d.current_company and re.search(r"current\s+(company|employer|organi[sz]ation)|present\s+(company|employer)", q, re.I):
        return Raw("text", d.current_company)
    return None


def _r_role(q: str, d: ProfileData) -> Raw | None:
    if d.current_role and re.search(r"current\s+(designation|role|job title|position)", q, re.I):
        return Raw("text", d.current_role)
    return None


def _r_education(q: str, d: ProfileData) -> Raw | None:
    if d.education and re.search(r"highest\s+(qualification|education|degree)|educational qualification", q, re.I):
        e = d.education[0]
        return Raw("text", f"{e.degree}" + (f" in {e.field}" if e.field else ""))
    return None


def _r_contact(q: str, d: ProfileData) -> Raw | None:
    if d.email and re.search(r"e-?mail", q, re.I):
        return Raw("text", d.email)
    if d.phone and re.search(r"phone|mobile|contact number", q, re.I):
        return Raw("text", d.phone)
    if re.search(r"^\s*(what is |please enter )?your (full )?name", q, re.I):
        return Raw("text", d.name)
    return None


def _r_names_links(q: str, d: ProfileData) -> Raw | None:
    parts = d.name.split()
    if re.search(r"^\s*(legal )?first name|given name", q, re.I) and parts:
        return Raw("text", parts[0])
    if re.search(r"^\s*(legal )?(last|sur|family) ?name", q, re.I) and len(parts) > 1:
        return Raw("text", parts[-1])
    if re.search(r"^\s*(full |legal )?name\b", q, re.I):
        return Raw("text", d.name)
    for key, rx in (("linkedin", r"linked ?in"), ("github", r"git ?hub"), ("portfolio", r"portfolio|personal (web)?site|website|blog")):
        url = d.links.get(key) or (d.links.get("website") if key == "portfolio" else "")
        if url and re.search(rx, q, re.I):
            return Raw("text", url)
    return None


# Order matters: more specific rules first.
RULES: list[Callable[[str, ProfileData], Raw | None]] = [
    _r_notice, _r_expected_ctc, _r_current_ctc, _r_relocate, _r_skill_exp, _r_total_exp,
    _r_pref_location, _r_location, _r_company, _r_role, _r_education, _r_names_links, _r_contact,
]


def _fmt_num(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


def format_raw(raw: Raw, q: Question) -> str | None:
    """Render a rule's raw value for the field type; None if it can't be expressed in the offered options."""
    opts = q.options
    is_yn_options = bool(opts) and all(norm(o).split()[:1] in (["yes"], ["no"]) for o in opts)

    if raw.kind == "bool" or (is_yn_options and raw.kind in ("years", "text")):
        flag = bool(raw.value) if raw.kind == "bool" else (float(raw.value) > 0 if raw.kind == "years" else True)
        return (pick_yes_no(flag, opts) if opts else ("Yes" if flag else "No"))
    if raw.kind == "days":
        days = int(raw.value)  # type: ignore[arg-type]
        if opts:
            return pick_notice_option(days, opts)
        return str(days) if q.input_type == "number" else f"{days} days"
    if raw.kind in ("lpa", "years"):
        v = float(raw.value)  # type: ignore[arg-type]
        if opts:
            return pick_numeric_option(v, opts)
        if q.input_type == "number":
            return _fmt_num(v)
        return f"{_fmt_num(v)} LPA" if raw.kind == "lpa" else f"{_fmt_num(v)} years"
    text = str(raw.value)
    return pick_option(text, opts) if opts else text


def rule_answer(q: Question, data: ProfileData) -> Answer | None:
    """Deterministic answer from profile_data.yaml, or None."""
    for ca in data.custom_answers:  # user-defined overrides always win
        try:
            hit = re.search(ca.match, q.text, re.I)
        except re.error:
            continue
        if hit:
            v = pick_option(ca.answer, q.options) if q.options else ca.answer
            if v:
                return Answer(v, "custom", 1.0)
    # A CTC of 0 means "not filled in yet": never answer (or let the LLM guess) - skip the job instead.
    for rx, val in ((EXPECTED_CTC_RX, data.expected_ctc_lpa), (CURRENT_CTC_RX, data.current_ctc_lpa)):
        if re.search(rx, q.text, re.I) and not val and not data.answer_ctc_even_if_zero:
            return Answer(None, "unset", 0.0, "skip_job")
    if re.search(r"relocat", q.text, re.I) and q.options and not all(norm(o).split()[:1] in (["yes"], ["no"]) for o in q.options):
        # "Which of these locations are you willing to relocate to?" -> pick option(s) matching your locations
        if data.willing_to_relocate:
            mine = [norm(x) for x in [*data.preferred_locations, data.location] if x]
            picks = [o for o in q.options if any(m and (m in norm(o) or norm(o) in m) for m in mine)]
            if picks:
                return Answer("||".join(picks) if q.input_type == "checkbox" else picks[0], "rule", 0.9)
        else:
            none = next((o for o in q.options if re.search(r"none|not willing|no ", o, re.I)), None)
            if none:
                return Answer(none, "rule", 0.9)
    for rule in RULES:
        raw = rule(q.text, data)
        if raw is not None:
            v = format_raw(raw, q)
            if v:
                return Answer(v, "rule", 0.95)
    return None


# --------------------------------------------------------------------------- #
# Agent
# --------------------------------------------------------------------------- #
LLM_SYSTEM = (
    "You are filling in a job application on behalf of the candidate described in CANDIDATE DATA.\n"
    "STRICT RULES:\n"
    "1. Answer TRUTHFULLY and ONLY from CANDIDATE DATA. Never invent employers, skills, numbers, "
    "certifications or dates. Reasonable direct inferences are allowed (e.g. a skill listed with years > 0 means 'Yes').\n"
    "2. If the data does not contain what is needed, set \"answerable\": false.\n"
    "3. Be concise. Free text: at most 2 short sentences. Number fields: digits only. Yes/No: exactly 'Yes' or 'No'.\n"
    "4. If OPTIONS are given, \"answer\" must be exactly one option's text (for checkboxes, options joined by '||').\n"
    "5. Reply with ONE JSON object only: {\"answerable\": true|false, \"answer\": string, \"confidence\": 0..1}."
)


class QAAgent:
    def __init__(self, cfg: QACfg, repo: Repository, llm: LLMProvider | None, context: str = "") -> None:
        self.cfg, self.repo, self.llm, self.context = cfg, repo, llm, context

    def system_prompt(self) -> str:
        """Fixed truthfulness rules + the owner's standing requirements from CONTEXT.md (if loaded)."""
        if not self.context:
            return LLM_SYSTEM
        return (LLM_SYSTEM + "\n\nOWNER'S STANDING REQUIREMENTS (follow them; they never override rule 1, truthfulness):\n"
                + self.context)

    @staticmethod
    def cache_key(q: Question) -> str:
        opts = hashlib.sha1("|".join(sorted(norm(o) for o in q.options)).encode()).hexdigest()[:10]
        return f"{norm(q.text)}|{q.input_type}|{opts}"

    async def answer(self, profile: str, data: ProfileData, q: Question, job: JobPosting | None = None) -> Answer:
        ans = await self._resolve(profile, data, q, job)
        self.repo.log_qa(profile, job.job_id if job else None, q.text, q.input_type, q.options, ans.value,
                         ans.source, ans.confidence, ans.action)
        log.info("Q&A", extra={"ctx": {"question": q.text[:120], "type": q.input_type, "answer": ans.value,
                                       "source": ans.source, "action": ans.action}})
        return ans

    async def _resolve(self, profile: str, data: ProfileData, q: Question, job: JobPosting | None) -> Answer:
        if (a := rule_answer(q, data)) is not None:
            return a

        key = self.cache_key(q)
        if (cached := self.repo.cache_get(profile, key)) is not None:
            return Answer(cached, "cache", 0.9)

        if self.cfg.use_llm and self.llm is not None:
            if (a := await self._ask_llm(data, q, job)) is not None:
                if a.confidence >= self.cfg.min_confidence and a.value:
                    self.repo.cache_put(profile, key, q.text, a.value, "llm")
                    return a
                log.info("LLM answer rejected (confidence %.2f)", a.confidence)
        return self._policy(q)

    async def _ask_llm(self, data: ProfileData, q: Question, job: JobPosting | None) -> Answer | None:
        ctx = json.dumps(data.llm_context(self.cfg.share_contact_with_llm), default=str, indent=1)
        prompt = (f"CANDIDATE DATA:\n{ctx}\n\n"
                  + (f"JOB: {job.title} at {job.company}\n" if job else "")
                  + f"QUESTION: {q.text}\nFIELD TYPE: {q.input_type}\n"
                  + (f"OPTIONS: {json.dumps(q.options)}\n" if q.options else ""))
        try:
            obj = extract_json(await self.llm.complete(self.system_prompt(), prompt, json_mode=True, max_tokens=250))  # type: ignore[union-attr]
        except LLMError as e:
            log.warning("LLM could not answer question: %s", e)
            return None
        if not obj.get("answerable", False):
            return Answer(None, "llm", 0.0)
        raw = str(obj.get("answer", "")).strip()
        try:
            conf = float(obj.get("confidence", 0))
        except (TypeError, ValueError):
            conf = 0.0
        value = self._coerce(raw, q)
        return Answer(value, "llm", conf if value else 0.0)

    @staticmethod
    def _coerce(raw: str, q: Question) -> str | None:
        """Force the LLM reply into the shape the field accepts."""
        if q.options:
            if q.input_type == "checkbox":
                picks = [pick_option(p, q.options) for p in raw.split("||")]
                picks = [p for p in picks if p]
                return "||".join(dict.fromkeys(picks)) or None
            return pick_option(raw, q.options)
        if q.input_type == "number":
            m = _NUM.search(raw.replace(",", ""))
            return m[0] if m else None
        return raw[:500] or None

    def _policy(self, q: Question) -> Answer:
        p = self.cfg.unanswerable_policy
        if p == "use_default":
            kind = ("number" if q.input_type == "number" else "textarea" if q.input_type == "textarea" else "text")
            default = self.cfg.default_answers.get(kind)
            if q.options:
                yn = all(norm(o).split()[:1] in (["yes"], ["no"]) for o in q.options)
                default = self.cfg.default_answers.get("yes_no") if yn else None
                default = pick_option(default, q.options) if default else None
            if default:
                return Answer(default, "default", 0.3)
            log.warning("no default configured for question type %s; skipping job", q.input_type)
            return Answer(None, "none", 0.0, "skip_job")
        if p == "pause_and_notify":
            return Answer(None, "none", 0.0, "pause")
        return Answer(None, "none", 0.0, "skip_job")
