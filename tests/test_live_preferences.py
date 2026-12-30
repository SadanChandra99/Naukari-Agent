"""Preferences saved in the UI while a run is going must apply to the very next job (no restart, no new run)."""
from __future__ import annotations

from pathlib import Path

from app.ai.matcher import Matcher
from app.config import load_settings
from app.jobs import JobPosting
from app.profile_store import ProfileParams, ProfileStore


def test_saved_changes_reach_a_running_job_loop(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "config" / "profiles"
    (root / "_template").mkdir(parents=True)
    (root / "_template" / "profile_data.yaml").write_text("name: T\ntotal_experience_years: 0\n")
    store = ProfileStore(root)
    store.create("Jane", "Jane", ProfileParams(expected_ctc_lpa=20, notice_period_days=60))
    s = load_settings(None)
    prof = s.get_profile("Jane")
    _, data, cfg = s.live(prof)
    assert data.expected_ctc_lpa == 20 and data.notice_period_days == 60 and "Acme" not in cfg.company_blacklist

    # the user edits preferences in the UI while the run is in progress (PUT /profiles/Jane -> store.update + refresh_settings)
    store.update("Jane", ProfileParams(expected_ctc_lpa=35, notice_period_days=15, company_blacklist=["Acme"]))
    fresh = load_settings(None)
    for name in type(fresh).model_fields:
        if name != "config_path":
            setattr(s, name, getattr(fresh, name))

    prof2, data2, cfg2 = s.live(prof, data)  # called with the OLD profile object, as a long run holds it
    assert data2.expected_ctc_lpa == 35 and data2.notice_period_days == 15
    assert "Acme" in cfg2.company_blacklist
    job = JobPosting(job_id="1", title="Java Developer", company="Acme Corp", url="u", description="")
    assert Matcher.preference_conflict(job, cfg2).startswith("company blacklisted")
    assert Matcher.preference_conflict(job, cfg) == ""
