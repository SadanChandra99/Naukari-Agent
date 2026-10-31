from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import ProfileData, SearchCfg  # noqa: E402
from app.db.repository import Repository  # noqa: E402


@pytest.fixture()
def data() -> ProfileData:
    return ProfileData(
        name="Test User", email="t@example.com", phone="9999999999",
        total_experience_years=5, current_ctc_lpa=18, expected_ctc_lpa=24, notice_period_days=30,
        location="Bengaluru", preferred_locations=["Hyderabad", "Pune"], current_company="Acme",
        current_role="Senior Software Engineer", willing_to_relocate=True,
        skills=[{"name": "Python", "years": 5}, {"name": "FastAPI", "years": 3}, {"name": "AWS", "years": 3},
                {"name": "Docker", "years": 2.5}, {"name": "Machine Learning", "years": 0}],
        education=[{"degree": "B.Tech", "field": "Computer Science"}],
        custom_answers=[{"match": "authorized to work", "answer": "Yes"}],
    )


@pytest.fixture()
def cfg() -> SearchCfg:
    return SearchCfg(keywords=["Python Developer"], locations=["Bengaluru"], experience_min=3, experience_max=8,
                     min_match_score=70, exclude_keywords=["intern", "unpaid"])


@pytest.fixture()
def repo() -> Repository:
    r = Repository(":memory:", "Asia/Kolkata")
    yield r
    r.close()
