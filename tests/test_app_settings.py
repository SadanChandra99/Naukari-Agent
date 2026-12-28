"""Machine settings edited in the UI, and per-user logins that never fall back to a shared/global login."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from app import app_settings as ui
from app.config import load_settings
from tests.test_api_v1 import H, add_user, env  # noqa: F401  (fixture re-used)


def _user(tmp_path: Path, name: str, dotenv: str = "") -> Path:
    d = tmp_path / "config" / "profiles" / name
    d.mkdir(parents=True)
    (d / "profile_data.yaml").write_text("name: Jane\ntotal_experience_years: 3\nlocation: Pune\n")
    if dotenv:
        (d / ".env").write_text(dotenv)
    return d


def test_the_users_own_login_wins_and_there_is_no_global_fallback(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    _user(tmp_path, "jane", "NAUKRI_EMAIL=jane@x.com\nNAUKRI_PASSWORD=janepw\nLINKEDIN_EMAIL=jane@li.com\nLINKEDIN_PASSWORD=lipw\n")
    _user(tmp_path, "bob")
    monkeypatch.setenv("NAUKRI_EMAIL", "shared@x.com")  # a shared, un-suffixed login must never be used
    monkeypatch.setenv("NAUKRI_PASSWORD", "sharedpw")
    monkeypatch.setenv("NAUKRI_EMAIL_JANE", "other@x.com")
    monkeypatch.setenv("NAUKRI_PASSWORD_JANE", "otherpw")
    s = load_settings(env=os.environ, app_settings=False)
    jane, bob = s.get_profile("jane"), s.get_profile("bob")
    assert s.credentials(jane) == ("jane@x.com", "janepw")  # her own folder beats an env var
    assert s.linkedin_credentials(jane) == ("jane@li.com", "lipw")
    with pytest.raises(Exception, match="missing credentials"):
        s.credentials(bob)  # bob has none and does NOT borrow anybody else's
    with pytest.raises(Exception, match="missing LinkedIn"):
        s.linkedin_credentials(bob)


def test_saved_settings_are_validated_merged_and_secrets_are_private(tmp_path):
    d = tmp_path / "data"
    ui.save(d, {"llm.provider": "groq", "llm.groq.model": "m1", "browser.headless": True, "schedule.timezone": "Europe/London"})
    assert ui.load(d)["llm"]["groq"]["model"] == "m1"
    with pytest.raises(ValueError):
        ui.save(d, {"llm.provider": "skynet"})
    with pytest.raises(ValueError):
        ui.save(d, {"storage.data_dir": "/etc"})  # only the whitelisted keys can be set
    with pytest.raises(ValueError):
        ui.save(d, {"browser.headless": "yes"})
    ui.save(d, {"llm.groq.model": ""})  # empty = back to the default
    assert "model" not in ui.load(d)["llm"].get("groq", {})
    ui.save_secrets(d, {"GROQ_API_KEY": "gsk-123"})
    assert ui.secrets_set(d)["GROQ_API_KEY"] is True
    assert (d / "app_secrets.json").stat().st_mode & 0o077 == 0
    with pytest.raises(ValueError):
        ui.save_secrets(d, {"PATH": "x"})


def test_settings_api_roundtrip_hides_keys_and_applies(env):  # noqa: F811
    r = env.c.get("/api/v1/settings", headers=H).json()
    assert r["values"]["schedule.timezone"] and r["secrets"]["GROQ_API_KEY"] in (True, False)
    r = env.c.put("/api/v1/settings", json={"values": {"llm.provider": "none", "browser.headless": True}, "secrets": {"GEMINI_API_KEY": "AIza-secret"}}, headers=H)
    assert r.status_code == 200, r.text
    assert r.json()["secrets"]["GEMINI_API_KEY"] is True
    assert "AIza-secret" not in r.text and "AIza-secret" not in env.c.get("/api/v1/settings", headers=H).text
    assert env.c.put("/api/v1/settings", json={"values": {"llm.provider": "skynet"}}, headers=H).status_code == 422
    assert env.c.put("/api/v1/settings", json={"values": {"storage.data_dir": "/"}}, headers=H).status_code == 422
    assert env.c.delete("/api/v1/settings/secrets/GEMINI_API_KEY", headers=H).status_code == 204
    assert env.c.delete("/api/v1/settings/secrets/PATH", headers=H).status_code == 404
    assert env.c.get("/api/v1/settings").status_code == 401
