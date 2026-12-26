"""Job posting model shared by search, matching and apply."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class JobPosting:
    job_id: str
    url: str
    raw_url: str = ""  # original href with query params; alternate URL if the canonical one errors
    title: str = ""
    company: str = ""
    location: str = ""
    experience_text: str = ""
    exp_min: float | None = None
    exp_max: float | None = None
    salary_text: str = ""
    salary_min_lpa: float | None = None
    salary_max_lpa: float | None = None
    skills: list[str] = field(default_factory=list)
    description: str = ""
    posted_text: str = ""
    posted_hours: float | None = None
    employment_type: str = ""
    external_apply: bool = False
    already_applied: bool = False
    source: str = "search"  # search | recommended
    platform: str = "naukri"  # naukri | linkedin
    apply_type: str = ""  # linkedin: "easy_apply" | "external" | "" (unknown)
    external_url: str = ""  # linkedin: the employer / ATS URL once resolved
    work_mode: str = ""  # remote | hybrid | on-site | ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["description"] = self.description[:4000]  # keep DB rows small
        return d
