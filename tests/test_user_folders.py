from __future__ import annotations

from pathlib import Path

import pytest

from app.config import ProfileCfg, Settings, discover_profiles
from app.errors import ConfigError


def _user(root: Path, name: str, resume: str | None = "resume.pdf", data: bool = True) -> Path:
    d = root / name
    d.mkdir(parents=True)
    if data:
        (d / "profile_data.yaml").write_text("name: x\n")
    if resume:
        (d / resume).write_bytes(b"%PDF")
    return d


def test_folders_become_profiles(tmp_path: Path) -> None:
    _user(tmp_path, "Jane_Doe")
    _user(tmp_path, "John_Smith", resume="John CV.docx")
    _user(tmp_path, "_template")
    (tmp_path / "notauser").mkdir()
    found = {p["name"]: p for p in discover_profiles(tmp_path, [])}
    assert set(found) == {"Jane_Doe", "John_Smith"}
    assert found["Jane_Doe"]["resume_path"].endswith("Jane_Doe/resume.pdf")
    assert found["John_Smith"]["resume_path"].endswith("John CV.docx")


def test_explicit_entry_wins_and_overrides_yaml_applies(tmp_path: Path) -> None:
    d = _user(tmp_path, "me")
    (d / "overrides.yaml").write_text("search: {experience_min: 2}\nenabled: false\n")
    p = discover_profiles(tmp_path, [{"name": "me", "resume_path": "x.pdf"}])[0]
    assert p["resume_path"] == "x.pdf" and p["search"] == {"experience_min": 2} and p["enabled"] is False
    Settings(profiles=[p])  # valid


def test_folder_env_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = _user(tmp_path, "Jane_Doe")
    monkeypatch.delenv("NAUKRI_EMAIL_JANE_DOE", raising=False)
    monkeypatch.delenv("NAUKRI_PASSWORD_JANE_DOE", raising=False)
    prof = ProfileCfg(name="Jane_Doe", folder=str(d))
    s = Settings(profiles=[prof])
    with pytest.raises(ConfigError):
        s.credentials(prof)
    (d / ".env").write_text("NAUKRI_EMAIL=j@x.com\nNAUKRI_PASSWORD=pw\n")
    assert s.credentials(prof) == ("j@x.com", "pw")
