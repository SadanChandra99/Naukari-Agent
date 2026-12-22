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


_ALIASES = {  # question wording -> skill name in profile_data.yaml
    "springboot": "Spring Boot", "spring": "Spring Boot", "microservice": "Microservices", "rest": "REST API",
    "restful": "REST API", "rest apis": "REST API", "k8s": "Kubernetes", "mongo": "MongoDB", "postgres": "PostgreSQL",
    "js": "JavaScript", "ts": "TypeScript", "reactjs": "React", "react js": "React", "angularjs": "Angular",
    "jpa": "Spring Data JPA", "sql server": "MS SQL Server", "mssql": "MS SQL Server", "core java": "Java",
    "java 8": "Java", "java 11": "Java", "java 17": "Java", "genai": "LLM", "generative ai": "LLM",
    "gen ai": "LLM", "llms": "LLM", "langchain": "LLM", "apache kafka": "Kafka", "ci cd": "Jenkins",
    "api": "REST API", "apis": "REST API", "fde": "Forward Deployed Engineering",
}


def _skill_in_question(q: str, data: ProfileData) -> tuple[str, float] | None:
    qn = f" {norm(q)} "
    for s in sorted(data.skills, key=lambda s: -len(s.name)):
        if f" {norm(s.name)} " in qn:
            return s.name, s.years
    by_name = {norm(s.name): s for s in data.skills}
    for alias, target in sorted(_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if f" {alias} " in qn and norm(target) in by_name:
            return target, by_name[norm(target)].years
    return None


def _r_notice(q: str, d: ProfileData) -> Raw | None:
    if re.search(r"currently serving|are you serving", q, re.I):
        return Raw("bool", d.serving_notice)
    if re.search(r"notice\s*period|joining time|how soon .*join|when can you join|available to join|"
                 r"earliest .*join|days .*join", q, re.I):
        return Raw("days", d.notice_period_days)
    return None


EXPECTED_CTC_RX = r"expected\s+(\w+\s+){0,2}(ctc|salary|compensation|annual|lpa)|ctc\s+expect|salary\s+expectation|expected\s+lpa"
CURRENT_CTC_RX = r"(current|present|existing|last drawn)\s+(\w+\s+){0,2}(ctc|salary|compensation|annual|lpa)|ctc\s+current"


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


def _r_immediate(q: str, d: ProfileData) -> Raw | None:
    if re.search(r"immediate(ly)?\s+(joiner|join|available)|join immediately|can you join within\s*(15|30|\d+)", q, re.I):
        m = re.search(r"within\s*(\d+)", q, re.I)
        limit = int(m[1]) if m else 15
        return Raw("bool", d.notice_period_days <= limit)
    return None


def _r_employed(q: str, d: ProfileData) -> Raw | None:
    if re.search(r"currently (employed|working)|are you employed", q, re.I):
        return Raw("bool", bool(d.current_company))
    return None


def _r_degree(q: str, d: ProfileData) -> Raw | None:
    if not d.education:
        return None
    e = d.education[0]
    if re.search(r"(year of|graduation|passing|passout|pass-out).{0,20}(year|graduation|passing)?|when did you graduate", q, re.I) \
            and re.search(r"year|when", q, re.I) and getattr(e, "year", None):
        return Raw("text", str(e.year))
    if re.search(r"\b(b\.?\s?tech|b\.?\s?e|bachelor|graduate|graduation|degree)\b", q, re.I) and _YN_START.match(q):
        return Raw("bool", True)
    if re.search(r"university|college|institute|school", q, re.I) and re.search(r"name|which|what", q, re.I) \
            and getattr(e, "institution", None):
        return Raw("text", e.institution)
    return None


def _r_unlisted_skill(q: str, d: ProfileData) -> Raw | None:
    """Skill questions about a technology that is NOT in profile_data.yaml: the owner's rule is 'not listed = cannot
    claim it', so answer No / 0 years (truthful, and lets the application proceed instead of being skipped)."""
    if _skill_in_question(q, d):
        return None
    if _YN_START.match(q) and re.search(r"experience|hands-?on|worked|familiar|knowledge|exposure", q, re.I):
        return Raw("bool", False, yes_no_question=True)
    if re.search(r"how many years.*(experience|exposure)|years of experience (in|with|on)", q, re.I) \
            and not re.search(r"total|overall|relevant|work|professional|java|backend|software", q, re.I):
        return Raw("years", 0)
    return None


def _r_f2f(q: str, d: ProfileData) -> Raw | None:
    """Owner rule: anything about a face-to-face / in-person interview or drive is answered Yes."""
    if re.search(r"face[\s-]*to[\s-]*face|\bf2f\b|in[\s-]*person\s+(interview|round|discussion|drive|meeting|assessment)|"
                 r"(interview|round|drive).{0,30}\bin[\s-]*person\b|walk[\s-]*in", q, re.I):
        return Raw("bool", True)
    return None


# Order matters: more specific rules first.
RULES: list[Callable[[str, ProfileData], Raw | None]] = [
    _r_f2f, _r_notice, _r_expected_ctc, _r_current_ctc, _r_relocate, _r_skill_exp, _r_total_exp,
    _r_immediate, _r_employed, _r_pref_location, _r_location, _r_company, _r_role, _r_education, _r_degree,
    _r_names_links, _r_contact, _r_unlisted_skill,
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
        if raw.kind == "lpa":
            if re.search(r"\b(inr|rupees?|rs\.?)\b|₹", q.text, re.I) and not re.search(r"lac|lakh|lpa", q.text, re.I):
                return str(int(round(v * 100000)))  # "expected annual CTC in INR" -> full rupees
            if q.input_type == "number" or re.search(r"lac|lakh|lpa", q.text, re.I):
                return _fmt_num(v)  # unit is already in the question: digits only
            return f"{_fmt_num(v)} LPA"
        return _fmt_num(v) if q.input_type == "number" else f"{_fmt_num(v)} years"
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
                return self._policy(q, a)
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

    BUILTIN_DEFAULTS = {"text": "Please refer to my resume.", "textarea": "Please refer to my resume.",
                        "number": "0", "yes_no": "Yes"}

    def _policy(self, q: Question, fallback: Answer | None = None) -> Answer:
        p = self.cfg.unanswerable_policy
        if p == "use_default":
            return self._default_answer(q, fallback)
        if p == "pause_and_notify":
            return Answer(None, "none", 0.0, "pause")
        return Answer(None, "none", 0.0, "skip_job")

    def _default_answer(self, q: Question, fallback: Answer | None) -> Answer:
        """Always produce an answer: the LLM's low-confidence value if any, else a sensible default for the field type."""
        if fallback is not None and fallback.value:
            return Answer(fallback.value, "llm-low", fallback.confidence)
        d = {**self.BUILTIN_DEFAULTS, **self.cfg.default_answers}
        if q.options:
            yn = all(norm(o).split()[:1] in (["yes"], ["no"]) for o in q.options)
            v = pick_option(d["yes_no"], q.options) if yn else None
            if not v:  # first real option (skip "Select..." placeholders)
                v = next((o for o in q.options if not re.match(r"\s*(select|choose|--|please)", o, re.I)), q.options[0])
            return Answer(v, "default", 0.3)
        kind = "number" if q.input_type == "number" else "textarea" if q.input_type == "textarea" else "text"
        return Answer(d[kind], "default", 0.3)
