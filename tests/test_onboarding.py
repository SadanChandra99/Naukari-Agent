from __future__ import annotations

import asyncio
import os
import time
import zipfile
from datetime import date
from pathlib import Path

import yaml

from app.config import ProfileCfg, ProfileData, Settings
from app.notify import Notifier
from app.onboarding.cv_extract import heuristic_extract, to_profile_yaml
from app.onboarding.watcher import Onboarder

CV = (Path(__file__).parent / "fixtures" / "sample_cv.txt").read_text()


def make_docx(path: Path, text: str) -> None:
    paras = "".join(f"<w:p><w:t>{ln.replace('&', '&amp;')}</w:t></w:p>" for ln in text.splitlines())
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f"<w:document><w:body>{paras}</w:body></w:document>")


def test_heuristics_extract_contact_experience_skills() -> None:
    d = heuristic_extract(CV, date(2026, 12, 22))
    assert (d["name"], d["email"], d["phone"], d["location"]) == ("Ravi Kumar", "ravi.kumar@example.com", "9876543210", "Hyderabad")
    assert d["total_experience_years"] == 7.5
    assert (d["current_company"], d["current_role"]) == ("Acme Technologies Pvt Ltd", "Senior Software Engineer")
    skills = {s["name"]: s["years"] for s in d["skills"]}
    assert skills["Java"] == 7.5 and skills["Kafka"] == 5.0 and skills["Python"] == 0  # years only from roles that use the skill
    assert d["education"][0]["degree"] == "B.Tech" and d["education"][0]["year"] == 2019


def test_generated_yaml_uses_agreed_defaults() -> None:
    text = to_profile_yaml(heuristic_extract(CV, date(2026, 12, 22)))
    data = ProfileData(**yaml.safe_load(text))
    assert (data.current_ctc_lpa, data.expected_ctc_lpa, data.notice_period_days, data.willing_to_relocate) == (15, 15, 0, True)
    assert data.preferred_locations[0] == "Hyderabad" and "TODO(user)" not in text


def test_overlapping_roles_are_not_double_counted() -> None:
    cv = "A B\nEXPERIENCE\nDev - X Corp  Jan 2020 - Dec 2021\nDev - Y Corp  Jun 2021 - Dec 2022\n"
    assert heuristic_extract(cv, date(2026, 1, 1))["total_experience_years"] == 3.0


def test_approval_gate_forces_dry_run(tmp_path: Path) -> None:
    folder = tmp_path / "u"
    folder.mkdir()
    (folder / "profile_data.yaml").write_text("name: x\n")
    prof = ProfileCfg(name="u", folder=str(folder), profile_data_path=str(folder / "profile_data.yaml"))
    s = Settings(profiles=[prof])
    s.search.dry_run = False
    (folder / "overrides.yaml").write_text("approved: false\n")
    assert s.effective_search(prof).dry_run is True
    (folder / "overrides.yaml").write_text("approved: true\n")
    assert s.effective_search(prof).dry_run is False  # live re-read, no restart
    (folder / "profile_data.yaml").write_text("name: x\ntotal_experience_years: 1  # TODO(user)\n")
    assert s.effective_search(prof).dry_run is True  # unresolved placeholders keep it dry-run


def _settings(tmp_path: Path) -> Settings:
    s = Settings()
    s.profiles_dir = str(tmp_path / "profiles")
    s.storage.data_dir = str(tmp_path / "data")
    s.onboarding.inbox_dir, s.onboarding.processed_dir = str(tmp_path / "inbox"), str(tmp_path / "done")
    s.onboarding.use_llm = False
    s.onboarding.stable_seconds = 1
    return s


def test_inbox_to_user_folder_and_dedupe(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    ob = Onboarder(s, None, Notifier(s.notify), naukri=False)
    f = ob.inbox / "ravi_cv.docx"
    make_docx(f, CV)
    os.utime(f, (time.time() - 60, time.time() - 60))
    rep = asyncio.run(ob.run_once())[0]
    assert rep["user"] == "Ravi_Kumar" and rep["state"] == "extracted"
    folder = tmp_path / "profiles" / "Ravi_Kumar"
    assert (folder / "resume.docx").exists() and (folder / "profile_data.yaml").exists()
    ov = yaml.safe_load((folder / "overrides.yaml").read_text())
    assert ov["approved"] is False and ov["search"]["locations"][0] == "Hyderabad"
    assert not f.exists() and list((tmp_path / "done").glob("*ravi_cv.docx"))
    # same file dropped again -> duplicate, folder untouched
    make_docx(f, CV)
    os.utime(f, (time.time() - 60, time.time() - 60))
    assert asyncio.run(ob.run_once())[0]["state"] == "duplicate"


def test_changing_file_is_not_processed_until_stable(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    ob = Onboarder(s, None, Notifier(s.notify), naukri=False)
    f = ob.inbox / "x.docx"
    make_docx(f, CV)
    assert ob.ready_files() == []  # first sight
    assert ob.ready_files() == []  # stable, but not for stable_seconds yet
    time.sleep(1.1)
    assert ob.ready_files() == [f]


def test_resume_update_keeps_hand_edited_profile(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    ob = Onboarder(s, None, Notifier(s.notify), naukri=False)
    f = ob.inbox / "a.docx"
    make_docx(f, CV)
    os.utime(f, (time.time() - 60, time.time() - 60))
    asyncio.run(ob.run_once())
    folder = tmp_path / "profiles" / "Ravi_Kumar"
    (folder / "profile_data.yaml").write_text("name: Ravi Kumar\n# hand edited\n")
    f2 = ob.inbox / "b.docx"
    make_docx(f2, CV + "\nCertifications\nAWS Certified Developer Associate\n")
    os.utime(f2, (time.time() - 60, time.time() - 60))
    asyncio.run(ob.run_once())
    assert "hand edited" in (folder / "profile_data.yaml").read_text()
    assert (folder / "profile_data.proposed.yaml").exists() and list(folder.glob("resume.*.bak.docx"))


def test_llm_output_is_grounded_in_the_cv() -> None:
    from app.ai.provider import LLMProvider
    from app.onboarding.cv_extract import llm_refine

    class Fake(LLMProvider):
        name = "fake"

        async def complete(self, *a, **k) -> str:
            return ('{"experience":[{"company":"Acme Technologies Pvt Ltd","title":"Senior Software Engineer","start":"2022-01","end":"Present"},'
                    '{"company":"Google","title":"Staff Engineer","start":"2015-01","end":"2018-01"}],'
                    '"education":[{"degree":"PhD","institution":"MIT"}]}')

    base = heuristic_extract(CV, date(2026, 12, 22))
    out = asyncio.run(llm_refine(base, CV, Fake()))
    assert [r["company"] for r in out["experience"]] == ["Acme Technologies Pvt Ltd"]  # invented Google role dropped
    assert out["education"] == base["education"]  # invented PhD dropped


def test_set_answers_script_fills_and_clears_todos(tmp_path, monkeypatch) -> None:
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[1]
    folder = root / "config" / "profiles" / "_pytest_user"
    folder.mkdir(parents=True)
    try:
        (folder / "profile_data.yaml").write_text(to_profile_yaml(heuristic_extract(CV, date(2026, 12, 22))))
        r = subprocess.run([sys.executable, "scripts/set_answers.py", "_pytest_user", "--current-ctc", "12", "--expected-ctc", "18",
                            "--notice-days", "30", "--relocate", "yes", "--serving-notice", "no", "--preferred-locations", "Pune,Hyderabad"],
                           cwd=root, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        d = ProfileData(**yaml.safe_load((folder / "profile_data.yaml").read_text()))
        assert (d.current_ctc_lpa, d.expected_ctc_lpa, d.notice_period_days, d.willing_to_relocate) == (12, 18, 30, True)
        assert d.preferred_locations == ["Pune", "Hyderabad"] and d.defaulted_fields() == []
    finally:
        import shutil
        shutil.rmtree(folder, ignore_errors=True)
