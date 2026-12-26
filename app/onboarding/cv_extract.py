"""CV -> structured profile data.

Two layers:
  1. deterministic heuristics (always run; no network): contact info, sections, date ranges, skills, education;
  2. optional LLM pass that returns structured JSON for the messy parts (roles/education). Every LLM string must be
     found verbatim in the CV text ("grounding") or it is dropped, so the model can't invent employers or skills.
Nothing that a CV can't contain (CTC, notice period, ...) is ever guessed: it is reported in `needs_user_input`.
"""
from __future__ import annotations

import logging
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from app.ai.provider import LLMProvider, extract_json
from app.config import CITY_INFO
from app.errors import AgentError, LLMError

log = logging.getLogger(__name__)

MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
_MON = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?"
_DATE = rf"(?:{_MON}\s*['’]?\s*\d{{2,4}}|\d{{1,2}}\s*[/.-]\s*\d{{4}}|\d{{4}})"
_PRESENT = r"(?:present|current|till\s*date|to\s*date|now|ongoing|today)"
RANGE_RX = re.compile(rf"({_DATE})\s*(?:-|–|—|to|until)\s*({_DATE}|{_PRESENT})", re.I)
EMAIL_RX = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PHONE_RX = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?([6-9]\d{4}[\s-]?\d{5})(?!\d)")
LINK_RX = {"linkedin": re.compile(r"(?:https?://)?(?:www\.)?linkedin\.com/[^\s,;)]+", re.I),
           "github": re.compile(r"(?:https?://)?(?:www\.)?github\.com/[^\s,;)]+", re.I)}
DEGREE_RX = re.compile(r"\b(b\.?\s?tech|b\.?\s?e\b|m\.?\s?tech|m\.?\s?e\b|mca|bca|b\.?\s?sc|m\.?\s?sc|mba|b\.?\s?com|m\.?\s?com|"
                       r"bachelor[^,\n]*|master[^,\n]*|diploma|ph\.?\s?d|b\.?\s?a\b|m\.?\s?a\b)", re.I)
CITIES = sorted({c.title() for c in CITY_INFO} | {"New Delhi", "Navi Mumbai"}, key=lambda c: -len(c))  # longest first: "New Delhi" before "Delhi"
_CITY_CANON = {"Bangalore": "Bengaluru", "Gurgaon": "Gurugram", "Mysore": "Mysuru", "Bombay": "Mumbai", "Madras": "Chennai"}
_SECTION_WORDS = {
    "summary": r"(?:professional\s+|career\s+)?(?:summary|objective|profile|about(?:\s+me)?)",
    "experience": r"(?:professional\s+|work\s+|relevant\s+|industry\s+)?(?:experience|employment(?:\s+history)?|work\s+history|career\s+history|background)",
    "education": r"(?:education(?:al)?(?:\s+qualifications?)?|academics?|academic\s+(?:background|qualifications?))",
    "skills": r"(?:(?:technical|key|core|primary|professional|functional|soft|hard|relevant|other)\s+)?(?:skills?|competenc(?:y|ies)|technologies|"
              r"tech\s+stack|skill\s+set|expertise|areas\s+of\s+expertise|strengths|tools?(?:\s*(?:&|and)\s*\w+)?|software|capabilities)(?:\s+(?:summary|&\s*\w+|and\s+\w+))?",
    "projects": r"(?:personal\s+|academic\s+|key\s+)?projects?",
    "certifications": r"(?:certifications?|courses|licen[sc]es)(?:\s+(?:&|and)\s+\w+)?",
}
SECTION_RX = {k: re.compile(rf"^\W*{v}\W*$", re.I) for k, v in _SECTION_WORDS.items()}
_NAME_STOP = re.compile(r"resume|curriculum|vitae|\bcv\b|profile|email|e-mail|phone|mobile|contact|@|\d{5,}|http|linkedin|"
                        r"address|objective|summary|engineer\b|developer\b|manager\b|analyst\b|consultant\b|director\b|specialist\b|executive\b|"
                        r"designer\b|officer\b|lead\b|head\b|architect\b|marketing|product|sales|finance|operations", re.I)

# Skills are taken from what the CV itself says (its skills section, "Tools: ..." / "Skills: ..." lines inside roles, and
# the LLM's grounded list) - there is no built-in vocabulary, so any profession works.
INLINE_SKILLS_RX = re.compile(r"^\W*(?:tools?|technologies|tech(?:nology)?\s+stack|skills?(?:\s+used)?|environment|software|platforms?|"
                              r"methodolog(?:y|ies)|key\s+skills)\s*[:\-–]\s*(.+)$", re.I)

NEEDS_USER = ["naukri_email", "naukri_password", "current_ctc_lpa", "expected_ctc_lpa", "notice_period_days"]  # a CV never contains these


# --------------------------------------------------------------------------- #
# Reading
# --------------------------------------------------------------------------- #
def read_cv_text(path: Path) -> str:
    """Plain text of a .pdf / .docx. Raises AgentError for unreadable/scanned/unsupported files."""
    ext = path.suffix.lower()
    text = ""
    try:
        if ext == ".docx":
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore")
            xml = re.sub(r"</w:p>|<w:br\s*/>|</w:tr>", "\n", xml)
            xml = re.sub(r"</w:tc>|<w:tab\s*/>", "  ", xml)
            text = re.sub(r"<[^>]+>", "", xml)
            for a, b in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'")):
                text = text.replace(a, b)
        elif ext == ".pdf":
            from pypdf import PdfReader
            text = "\n".join((pg.extract_text() or "") for pg in PdfReader(str(path)).pages)
        else:
            raise AgentError(f"unsupported resume type '{ext}' (use .pdf or .docx; convert .doc first)")
    except AgentError:
        raise
    except Exception as e:  # noqa: BLE001
        raise AgentError(f"could not read {path.name}: {type(e).__name__}: {e}") from e
    text = re.sub(r"[ \t\u00a0]+", " ", text).replace("\r", "")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) < 80:
        raise AgentError(f"{path.name} has no readable text (scanned image?). OCR it first or fill profile_data.yaml by hand.")
    return text


# --------------------------------------------------------------------------- #
# Heuristics
# --------------------------------------------------------------------------- #
def name_from_text(text: str) -> str:
    for line in text.splitlines()[:12]:
        line = re.sub(r"\s+", " ", line).strip(" |,-")
        words = line.split()
        if 2 <= len(words) <= 4 and not _NAME_STOP.search(line) and all(re.fullmatch(r"[A-Za-z.'-]+", w) for w in words):
            return " ".join(w.capitalize() if w.isupper() and len(w) > 1 else w for w in words)
    return ""


def name_from_filename(path: Path) -> str:
    stem = re.sub(r"(?i)(^|[_\-. ])(resume|cv|curriculum|vitae|updated|final|latest|new|v\d+|\d+)(?=$|[_\-. ])", " ", path.stem)
    return re.sub(r"\s+", " ", re.sub(r"[_\-.]+", " ", stem)).strip()


def slug(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_")


def split_sections(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"header": []}
    cur = "header"
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        key = next((k for k, rx in SECTION_RX.items() if len(line) <= 40 and rx.match(line.rstrip(":"))), None)
        if key:
            cur = key
            out.setdefault(cur, [])
            continue
        out.setdefault(cur, []).append(line)
    return out


def _to_month(tok: str, today: date) -> tuple[int, int] | None:
    t = tok.strip().lower()
    if re.fullmatch(_PRESENT, t):
        return today.year, today.month
    m = re.match(rf"({_MON})\s*['’]?\s*(\d{{2,4}})", t)
    if m:
        y = int(m.group(2))
        return (y + 2000 if y < 100 else y), MONTHS[m.group(1)[:3]]
    m = re.match(r"(\d{1,2})\s*[/.-]\s*(\d{4})", t)
    if m and 1 <= int(m.group(1)) <= 12:
        return int(m.group(2)), int(m.group(1))
    m = re.fullmatch(r"(\d{4})", t)
    if m:
        return int(m.group(1)), 1
    return None


def _idx(ym: tuple[int, int]) -> int:
    return ym[0] * 12 + ym[1] - 1


def _fmt(ym: tuple[int, int]) -> str:
    return f"{ym[0]}-{ym[1]:02d}"


def months_union(ranges: list[tuple[int, int]]) -> int:
    total, end = 0, None
    for a, b in sorted(ranges):
        if end is None or a > end:
            total += b - a + 1
            end = b
        elif b > end:
            total += b - end
            end = b
    return total


def _is_header_line(ln: str) -> bool:
    """A role/company heading: short, not a bullet, not a sentence."""
    return (len(ln) <= 70 and not re.match(r"[•\-*▪●]", ln) and not ln.rstrip().endswith(".") and not RANGE_RX.search(ln)
            and not INLINE_SKILLS_RX.match(ln))


def parse_experience(lines: list[str], today: date) -> list[dict[str, Any]]:
    """Each date range starts a role; its heading is the date line (+ up to 2 short lines above); the rest until the
    next role's heading is the body."""
    hits = [(i, m) for i, ln in enumerate(lines) for m in [RANGE_RX.search(ln)] if m]
    heads: list[list[str]] = []
    for i, _ in hits:
        ctx = []
        for ln in reversed(lines[max(0, i - 2):i]):
            if not _is_header_line(ln):
                break
            ctx.insert(0, ln)
        heads.append(ctx)
    roles: list[dict[str, Any]] = []
    for n, (i, m) in enumerate(hits):
        a, b = _to_month(m.group(1), today), _to_month(m.group(2), today)
        if not a or not b or _idx(b) < _idx(a) or _idx(b) > _idx((today.year, today.month)) + 1:
            continue
        body_end = hits[n + 1][0] - len(heads[n + 1]) if n + 1 < len(hits) else len(lines)
        body = lines[i + 1:max(i + 1, body_end)]
        head_lines = [x for x in [*heads[n], RANGE_RX.sub("", lines[i]).strip(" |,-–—()")] if x]
        company, title = _split_company_title(head_lines)
        roles.append({"company": company, "title": title, "start": _fmt(a),
                      "end": "Present" if re.fullmatch(_PRESENT, m.group(2).strip(), re.I) else _fmt(b),
                      "_start": a, "_end": b, "highlights": [x.lstrip("•-*▪● ").strip() for x in body if len(x) > 25][:8],
                      "raw_header": head_lines, "body": "\n".join(body)})
    return roles


_ROLE_WORDS = re.compile(
    r"engineer|developer|consultant|analyst|manager|architect|lead\b|intern|associate|specialist|administrator|designer|tester|"
    r"scientist|officer|executive|programmer|sde|trainee|director|head\b|vice president|\bvp\b|president|chief|coordinator|"
    r"strategist|copywriter|writer|editor|marketer|marketing|recruiter|accountant|auditor|controller|supervisor|representative|"
    r"advisor|adviser|planner|buyer|merchandiser|teacher|lecturer|professor|trainer|nurse|therapist|technician|operator|"
    r"owner|founder|partner|principal|fellow|researcher|assistant|agent|artist|producer|animator|illustrator|"
    r"evangelist|ambassador|generalist|\bpm\b", re.I)


def _split_company_title(head_lines: list[str]) -> tuple[str, str]:
    parts: list[str] = []
    for ln in head_lines:
        parts += [p.strip() for p in re.split(r"\s+(?:at|@|\||[-–—])\s+|\s*\|\s*|,\s{2,}|\s{3,}", ln) if p.strip()]
    title = next((p for p in parts if _ROLE_WORDS.search(p) and len(p) < 70), "")
    company = next((p for p in parts if p != title and not _ROLE_WORDS.search(p) and len(p) < 70), "")
    return company, title


def parse_skills(sections: dict[str, list[str]]) -> list[str]:
    out: list[str] = []
    for ln in sections.get("skills", []):
        ln = ln.lstrip("•-*▪● ").strip()
        if ":" in ln and len(ln.split(":", 1)[0]) < 40:  # "Languages: Java, Python"
            ln = ln.split(":", 1)[1]
        for tok in re.split(r"[,;|•▪●/]\s*|\s{2,}", ln):
            tok = tok.strip(" .-")
            if 1 < len(tok) <= 30 and not re.search(r"\d{4}", tok) and len(tok.split()) <= 4:
                out.append(tok)
    seen, uniq = set(), []
    for t in out:
        if t.lower() not in seen:
            seen.add(t.lower())
            uniq.append(t)
    return uniq[:60]


def parse_education(lines: list[str]) -> list[dict[str, Any]]:
    out = []
    for ln in lines:
        m = DEGREE_RX.search(ln)
        if not m:
            continue
        yr = re.findall(r"(?:19|20)\d{2}", ln)
        rest = re.sub(r"\s+", " ", ln)
        field_m = re.search(r"(?:in|of|\()\s*([A-Za-z &]{3,40}?)(?:\)|,|\||-|$|\d)", rest[m.end() - 2:] if m else rest)
        inst_m = re.search(r"([A-Z][A-Za-z.&' ]+(?:University|Institute|College|School|IIT|NIT|IIIT)[A-Za-z.&' ]*)", rest)
        out.append({"degree": re.sub(r"\s+", " ", m.group(0)).strip(), "field": (field_m.group(1).strip() if field_m else ""),
                    "institution": inst_m.group(1).strip() if inst_m else "", "year": int(yr[-1]) if yr else None})
    return out[:4]


def parse_inline_skills(lines: list[str]) -> list[str]:
    """'Tools: Figma, Jira' / 'Skills used: SEO, GA4' style lines inside a role description."""
    out: list[str] = []
    for ln in lines:
        m = INLINE_SKILLS_RX.match(ln.lstrip("•-*▪● ").strip())
        if not m:
            continue
        for tok in re.split(r"[,;|•▪●]\s*|\s{2,}", m.group(1)):
            tok = tok.strip(" .-")
            if 1 < len(tok) <= 30 and not re.search(r"\d{4}", tok) and len(tok.split()) <= 4:
                out.append(tok)
    return out


def target_roles_from(roles: list[dict[str, Any]]) -> list[str]:
    """Distinct job titles held, newest first: the natural search keywords for this person."""
    seen: dict[str, str] = {}
    for r in sorted(roles, key=lambda r: r.get("_end") or (0, 0), reverse=True):
        t = (r.get("title") or "").strip()
        if t:
            seen.setdefault(t.lower(), t)
    return list(seen.values())[:5]


def _fmt_skill(token: str) -> str:
    """Capitalisation from the skills section wins; vocabulary hits keep their canonical spelling."""
    return token if any(c.isupper() for c in token[1:]) or token[:1].isupper() else token.title() if len(token) > 3 else token.upper()


def _round_half(x: float) -> float:
    return round(x * 2) / 2


def heuristic_extract(text: str, today: date | None = None, fallback_name: str = "") -> dict[str, Any]:
    today = today or date.today()
    sec = split_sections(text)
    header = "\n".join(sec["header"][:15]) or text[:600]
    conf: dict[str, float] = {}
    out: dict[str, Any] = {}

    out["name"] = name_from_text(text) or fallback_name
    conf["name"] = 0.9 if name_from_text(text) else 0.4 if fallback_name else 0.0
    em = EMAIL_RX.search(text)
    out["email"], conf["email"] = (em.group(0).lower(), 0.95) if em else ("", 0.0)
    ph = PHONE_RX.search(header + "\n" + text[:1500])
    out["phone"], conf["phone"] = (re.sub(r"\D", "", ph.group(1)), 0.85) if ph else ("", 0.0)
    out["links"] = {k: (v.group(0) if v.group(0).startswith("http") else "https://" + v.group(0))
                    for k, rx in LINK_RX.items() for v in [rx.search(text)] if v}
    city = next((c for c in [*CITIES, *_CITY_CANON] if re.search(rf"\b{c}\b", header, re.I)), "")
    out["location"] = _CITY_CANON.get(city, city)
    conf["location"] = 0.6 if city else 0.0

    summary = " ".join(sec.get("summary", []))[:600]
    out["summary"] = summary

    exp_lines = sec.get("experience") or text.splitlines()
    roles = parse_experience(exp_lines, today)
    ranges = [(_idx(r["_start"]), _idx(r["_end"])) for r in roles]
    months = months_union(ranges)
    out["total_experience_years"] = _round_half(months / 12)
    conf["total_experience_years"] = 0.8 if roles else 0.0
    out["experience"] = roles
    cur = next((r for r in roles if r["end"] == "Present"), None)
    out["current_company"] = cur["company"] if cur else ""
    out["current_role"] = cur["title"] if cur else ""

    listed = parse_skills(sec)
    inline = parse_inline_skills([ln for r in roles for ln in r["body"].splitlines()])
    names: dict[str, str] = {}
    for t in [*listed, *inline]:
        names.setdefault(t.lower(), t)
    skills = []
    for nm in names.values():
        rx = re.compile(rf"(?<![A-Za-z0-9+#]){re.escape(nm)}(?![A-Za-z0-9+#])", re.I)
        used = [(_idx(r["_start"]), _idx(r["_end"])) for r in roles if rx.search(r["body"] + " " + " ".join(r["raw_header"]))]
        yrs = _round_half(months_union(used) / 12) if used else None  # None = listed, but no role mentions it
        skills.append({"name": nm, "years": yrs, "estimated": True})
    out["skills"] = sorted(skills, key=lambda s: (-(s["years"] or 0), s["name"].lower()))[:50]
    conf["skills"] = 0.7 if listed else 0.4 if skills else 0.0
    out["target_roles"] = target_roles_from(roles)
    out["education"] = parse_education(sec.get("education", []) or [ln for ln in text.splitlines() if DEGREE_RX.search(ln)])
    conf["education"] = 0.7 if out["education"] else 0.0
    out["certifications"] = [ln.lstrip("•-*▪● ") for ln in sec.get("certifications", [])][:10]
    out["projects"] = [ln.lstrip("•-*▪● ") for ln in sec.get("projects", []) if len(ln) > 20][:6]
    out["confidence"] = conf
    return out


# --------------------------------------------------------------------------- #
# LLM refinement (grounded)
# --------------------------------------------------------------------------- #
LLM_SYSTEM = ("You extract structured data from a resume. Output ONLY JSON. Copy strings exactly as written in the resume; "
              "never invent, infer or improve anything. Use null/[] when absent.")
LLM_SCHEMA = ('{"experience":[{"company":"","title":"","start":"YYYY-MM","end":"YYYY-MM or Present","highlights":["..."]}],'
              '"education":[{"degree":"","field":"","institution":"","year":2020}],"summary":"","current_role":"","current_company":"",'
              '"skills":["skills, tools, methods or domain expertise written in the resume"],'
              '"next_job_titles":["up to 4 job titles this person would plausibly search for next, in their own profession"]}')


def _grounded(value: Any, haystack: str) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    return re.sub(r"\W+", "", value).lower() in haystack


def _ym(v: Any) -> tuple[int, int] | None:
    m = re.fullmatch(r"\s*(\d{4})-(\d{1,2})\s*", str(v or ""))
    return (int(m.group(1)), int(m.group(2))) if m and 1 <= int(m.group(2)) <= 12 else None


async def llm_refine(base: dict[str, Any], text: str, llm: LLMProvider) -> dict[str, Any]:
    """Merge LLM roles/education into the heuristic result, keeping only strings present in the CV."""
    hay = re.sub(r"\W+", "", text).lower()
    try:
        reply = await llm.complete(LLM_SYSTEM, f"RESUME:\n{text[:9000]}\n\nReturn JSON shaped like: {LLM_SCHEMA}",
                                   json_mode=True, max_tokens=1800)
        data = extract_json(reply)
    except (LLMError, ValueError) as e:
        log.info("LLM refinement skipped: %s", e)
        return base
    today = date.today()
    roles = []
    for r in data.get("experience") or []:
        if not (isinstance(r, dict) and _grounded(r.get("company"), hay) and _grounded(r.get("title"), hay)):
            continue
        a = _ym(r.get("start"))
        present = str(r.get("end") or "").strip().lower() == "present"
        end_ym = (today.year, today.month) if present else _ym(r.get("end"))
        if not a or not end_ym or _idx(end_ym) < _idx(a):
            continue
        body = " ".join(h for h in (r.get("highlights") or []) if _grounded(h, hay))
        roles.append({"company": r["company"].strip(), "title": r["title"].strip(), "start": _fmt(a),
                      "end": "Present" if present else _fmt(end_ym), "_start": a, "_end": end_ym,
                      "highlights": [h for h in (r.get("highlights") or []) if _grounded(h, hay)][:8], "raw_header": [], "body": body})
    out = dict(base)
    if roles:
        out["experience"] = roles
        out["total_experience_years"] = _round_half(months_union([(_idx(r["_start"]), _idx(r["_end"])) for r in roles]) / 12)
        cur = next((r for r in roles if r["end"] == "Present"), None)
        if cur:
            out["current_company"], out["current_role"] = cur["company"], cur["title"]
        out["confidence"] = {**base["confidence"], "total_experience_years": 0.9}
    edu = [e for e in (data.get("education") or []) if isinstance(e, dict) and _grounded(e.get("degree"), hay)]
    if edu:
        out["education"] = [{"degree": e["degree"], "field": e.get("field") or "", "institution": e.get("institution") if _grounded(e.get("institution"), hay) else "",
                             "year": e.get("year") if isinstance(e.get("year"), int) else None} for e in edu[:4]]
    if not out.get("summary") and _grounded(data.get("summary"), hay):
        out["summary"] = data["summary"]
    known = {s["name"].lower() for s in out.get("skills", [])}
    for sk in data.get("skills") or []:  # any profession: only skills the CV literally contains are kept
        if isinstance(sk, str) and 1 < len(sk.strip()) <= 40 and sk.strip().lower() not in known and _grounded(sk, hay):
            out.setdefault("skills", []).append({"name": sk.strip(), "years": None, "estimated": True})
            known.add(sk.strip().lower())
    out["skills"] = out.get("skills", [])[:60]
    titles = [t.strip() for t in (data.get("next_job_titles") or []) if isinstance(t, str) and 2 < len(t.strip()) <= 60]
    out["target_roles"] = list(dict.fromkeys([*target_roles_from(out["experience"]), *titles]))[:6]
    out["llm_used"] = True
    return out


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #
@dataclass
class Extraction:
    data: dict[str, Any]
    text: str
    needs_user_input: list[str] = field(default_factory=list)
    low_confidence: list[str] = field(default_factory=list)


async def extract_cv(path: Path, llm: LLMProvider | None = None, today: date | None = None) -> Extraction:
    text = read_cv_text(path)
    data = heuristic_extract(text, today, fallback_name=name_from_filename(path))
    if llm is not None and llm.name != "none":
        data = await llm_refine(data, text, llm)
    needs = list(NEEDS_USER)
    for k in ("email", "phone", "location", "name"):
        if not data.get(k):
            needs.append(k)
    if not data["experience"]:
        needs.append("experience (no dated roles found)")
    low = [k for k, v in data["confidence"].items() if v < 0.6]
    return Extraction(data, text, needs, low)


def to_profile_yaml(d: dict[str, Any]) -> str:
    """profile_data.yaml text. Only facts that are in the CV are written. Things a CV cannot contain (CTC, notice period,
    relocation) are left out on purpose: the agent never guesses them, and the UI asks the user for them."""
    import yaml

    def y(v: Any) -> str:
        return yaml.safe_dump(v, default_flow_style=True, allow_unicode=True, width=10_000).strip().removesuffix("...").strip()

    skills = "\n".join(f"  - {{name: {y(s['name'])}, years: {s['years'] if s['years'] is not None else 'null'}}}"
                       + ("   # estimated from role dates" if s["years"] else "   # listed on the CV; duration unknown")
                       for s in d["skills"]) or "  []"
    edu = "\n".join(f"  - {{degree: {y(e['degree'])}, field: {y(e['field'])}, institution: {y(e['institution'])}, year: {e['year'] if e['year'] else 'null'}}}"
                    for e in d["education"]) or "  []"
    links = "\n".join(f"  {k}: {v}" for k, v in d["links"].items())
    loc = d.get("location") or ""
    return f"""# Auto-extracted from the CV. Not in a CV and therefore NOT set (never guessed): current_ctc_lpa, expected_ctc_lpa,
# notice_period_days, willing_to_relocate. Add them in the UI (Edit user) so screening questions can be answered.
# Skill years are estimates from role dates; "null" = listed on the CV but not tied to a dated role.
name: {y(d['name'])}
email: {y(d['email'])}
phone: {y(d['phone'])}
total_experience_years: {d['total_experience_years']}   # computed from dated roles in the CV
location: {y(loc)}
preferred_locations: {y([loc] if loc else [])}
current_company: {y(d['current_company'])}
current_role: {y(d.get('current_role') or '')}
target_roles: {y(d.get('target_roles') or [])}
links:{chr(10) + links if links else ' {}'}
skills:
{skills}
education:
{edu}
custom_answers: []
"""
