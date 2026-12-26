"""Market scan: aggregate the titles and skills of live Naukri listings for a user's target roles.

Recruiters post these listings, so the skills they tag are the terms their searches and candidate matching revolve around.
`aggregate` is pure (unit-tested); `scan_market` does the browsing with the user's own logged-in session (read-only).
"""
from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from app.config import CITY_INFO, ProfileData, SearchCfg
from app.jobs import JobPosting
from app.util import clean_job_title, norm

log = logging.getLogger(__name__)
MAX_JOBS = 80


@dataclass
class MarketStats:
    jobs_scanned: int = 0
    skills: Counter = field(default_factory=Counter)  # display name -> number of listings that tag it
    titles: Counter = field(default_factory=Counter)
    keywords: list[str] = field(default_factory=list)
    locations: list[str] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)  # normalised -> most common display spelling

    def share(self, skill: str) -> float:
        return self.skills.get(self.names.get(norm(skill), skill), 0) / self.jobs_scanned if self.jobs_scanned else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"jobs_scanned": self.jobs_scanned, "keywords": self.keywords, "locations": self.locations,
                "skills": self.skills.most_common(40), "titles": self.titles.most_common(15)}


def clean_title(t: str) -> str:
    t = re.sub(r"\(.*?\)|\[.*?\]", " ", t)  # "(Remote)", "[Hyderabad]"
    m = re.match(r"^(.*?)\s*[-|/,]\s*([^-|/,]+)$", t)
    if m and (len(t) > 45 or norm(m.group(2)) in CITY_INFO or re.fullmatch(r"remote|hybrid|wfh|work from home|onsite", norm(m.group(2)))):
        t = m.group(1)  # "Marketing Manager - Mumbai" -> "Marketing Manager"
    return clean_job_title(re.sub(r"\s+", " ", t).strip())  # '' for listing text that is not a title (walk-in ads, dates, pipes)


def aggregate(jobs: list[JobPosting], keywords: list[str] | None = None, locations: list[str] | None = None) -> MarketStats:
    st = MarketStats(keywords=list(keywords or []), locations=list(locations or []))
    spell: dict[str, Counter] = {}
    seen: set[str] = set()
    for j in jobs:
        if j.job_id in seen:
            continue
        seen.add(j.job_id)
        st.jobs_scanned += 1
        for s in {norm(x): x.strip() for x in j.skills if x and x.strip()}.items():
            spell.setdefault(s[0], Counter())[s[1]] += 1
        if (t := clean_title(j.title)):
            st.titles[t] += 1
    for n, c in spell.items():
        st.names[n] = c.most_common(1)[0][0]
    st.skills = Counter({st.names[n]: sum(c.values()) for n, c in spell.items()})
    return st


async def scan_market(searcher: Any, page: Any, cfg: SearchCfg, data: ProfileData, limit: int = MAX_JOBS) -> MarketStats:
    """Browse Naukri for the user's own titles in their own cities (top 3 titles, first 2 cities, 2 result pages, last 15 days)."""
    keywords = list(dict.fromkeys(k for k in (cfg.keywords or [data.current_role, *data.target_roles]) if k))[:3]
    locations = list(dict.fromkeys(cfg.locations or [x for x in [data.location, *data.preferred_locations] if x]))[:2]
    scan_cfg = cfg.model_copy(update={"keywords": keywords, "locations": locations, "results_pages": 2, "freshness_days": 15,
                                      "freshness_hours": None, "salary_min_lpa": None, "experience_max": None, "experience_min": None})
    jobs = (await searcher.fetch_listings(page, scan_cfg, data))[:limit]
    log.info("market scan", extra={"ctx": {"jobs": len(jobs), "keywords": keywords, "locations": locations}})
    return aggregate(jobs, keywords, locations)
