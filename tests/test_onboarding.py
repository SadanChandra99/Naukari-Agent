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
    assert skills["Java"] == 7.5 and skills["Spring Boot"] == 5.0 and skills["Python"] is None  # years only from roles that use the skill; unknown stays unknown
    assert d["education"][0]["degree"] == "B.Tech" and d["education"][0]["year"] == 2019


def test_generated_yaml_never_invents_personal_facts() -> None:
    text = to_profile_yaml(heuristic_extract(CV, date(2026, 12, 22)))
    data = ProfileData(**yaml.safe_load(text))
    assert (data.current_ctc_lpa, data.expected_ctc_lpa, data.notice_period_days, data.willing_to_relocate) == (None, None, None, False)
    assert data.missing_fields() == ["current_ctc_lpa", "expected_ctc_lpa", "notice_period_days"]
    assert data.preferred_locations == ["Hyderabad"] and "TODO(user)" not in text  # the CV's own city, nothing hard-coded


def test_overlapping_roles_are_not_double_counted() -> None:
    cv = "A B\nEXPERIENCE\nDev - X Corp  Jan 2020 - Dec 2021\nDev - Y Corp  Jun 2021 - Dec 2022\n"
    assert heuristic_extract(cv, date(2026, 1, 1))["total_experience_years"] == 3.0


def test_there_is_no_approval_gate_or_dry_run(tmp_path: Path) -> None:
    folder = tmp_path / "u"
    folder.mkdir()
    (folder / "profile_data.yaml").write_text("name: x\ntotal_experience_years: 1  # TODO(user)\n")
    prof = ProfileCfg(name="u", folder=str(folder), profile_data_path=str(folder / "profile_data.yaml"))
    s = Settings(profiles=[prof])
    (folder / "overrides.yaml").write_text("approved: false\n")  # a leftover from the old gate is ignored
    assert not hasattr(s, "apply_allowed") and not hasattr(s.effective_search(prof), "dry_run")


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
    assert "approved" not in ov and ov["search"]["locations"][0] == "Hyderabad"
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
        assert d.preferred_locations == ["Pune", "Hyderabad"] and d.missing_fields() == []
    finally:
        import shutil
        shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------- any profession ---------------------------------------------------
def _fixture(name: str) -> str:
    return (Path(__file__).parent / "fixtures" / name).read_text()


def test_marketing_cv_is_extracted_without_any_tech_assumptions() -> None:
    d = heuristic_extract(_fixture("cv_marketing.txt"), date(2026, 12, 22))
    assert (d["name"], d["email"], d["location"]) == ("Priya Nair", "priya.nair@example.com", "Mumbai")
    assert (d["current_company"], d["current_role"]) == ("BrightCart Retail", "Senior Digital Marketing Manager")
    names = {s["name"] for s in d["skills"]}
    assert {"Performance Marketing", "SEO", "Content Strategy", "Budget Management", "HubSpot", "Google Analytics 4"} <= names
    assert d["target_roles"][:2] == ["Senior Digital Marketing Manager", "Marketing Executive"]
    assert d["education"][0]["degree"] == "MBA"
    yaml_text = to_profile_yaml(d)
    assert "Java" not in yaml_text and "Hyderabad" not in yaml_text and "15" not in yaml_text.split("skills:")[0].replace("2018", "")


def test_product_manager_cv_is_extracted_without_any_tech_assumptions() -> None:
    d = heuristic_extract(_fixture("cv_product.txt"), date(2026, 12, 22))
    assert (d["name"], d["location"], d["phone"]) == ("Arjun Mehta", "Bengaluru", "9811122233")
    assert (d["current_company"], d["current_role"]) == ("PayWave", "Senior Product Manager")
    names = {s["name"] for s in d["skills"]}
    assert {"Product Strategy", "User Research", "Stakeholder Management", "Mixpanel", "A/B Testing"} <= names
    assert d["total_experience_years"] == 7.5
    assert d["target_roles"] == ["Senior Product Manager", "Associate Product Manager"]


def test_new_user_search_config_comes_from_their_own_cv(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    ob = Onboarder(s, None, Notifier(s.notify), naukri=False)
    cv = tmp_path / "Priya_Nair_Resume.docx"
    make_docx(cv, _fixture("cv_marketing.txt"))
    rep = asyncio.run(ob.process(cv))
    assert rep["user"], rep
    ov = yaml.safe_load((Path(s.profiles_dir) / rep["user"] / "overrides.yaml").read_text())["search"]
    assert ov["keywords"][0] == "Senior Digital Marketing Manager" and ov["locations"] == ["Mumbai"]
    assert "Developer" not in " ".join(ov["keywords"]) and "intern" in ov["exclude_keywords"]


def test_fresher_is_not_told_to_avoid_internships(tmp_path: Path) -> None:
    s = _settings(tmp_path)
    ob = Onboarder(s, None, Notifier(s.notify), naukri=False)
    cv = tmp_path / "Fresh_Grad.docx"
    make_docx(cv, "Neha Rao\nPune | neha@example.com | 9000011111\n\nEXPERIENCE\nMarketing Intern - Zed Media    Jan 2026 - Present\n"
                  "• Wrote social media copy for three consumer brands every week.\n\nSKILLS\nCopywriting, Canva\n")
    rep = asyncio.run(ob.process(cv))
    ov = yaml.safe_load((Path(s.profiles_dir) / rep["user"] / "overrides.yaml").read_text())["search"]
    assert "exclude_keywords" not in ov
