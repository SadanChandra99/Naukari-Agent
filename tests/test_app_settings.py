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


def test_claude_cli_settings_are_accepted_and_numbers_are_checked(tmp_path) -> None:
    from app import app_settings as ui

    d = tmp_path
    ui.save(d, {"llm.provider": "claude_cli", "llm.claude_cli.daily_limit": 50, "llm.claude_cli.max_parallel": 3, "llm.claude_cli.bridge_url": "http://host.docker.internal:9324"})
    assert ui.load(d)["llm"]["claude_cli"]["daily_limit"] == 50
    ui.save(d, {"llm.claude_cli.daily_limit": 0})  # 0 = unlimited is a real value, not "back to default"
    assert ui.load(d)["llm"]["claude_cli"]["daily_limit"] == 0
    for bad in ("many", -1, True, 10 ** 9):
        with pytest.raises(ValueError):
            ui.save(d, {"llm.claude_cli.daily_limit": bad})
    assert "CLAUDE_BRIDGE_TOKEN" in ui.SECRET_NAMES


def test_claude_cli_api_status_selfcheck_and_test_button(env, tmp_path) -> None:  # noqa: F811
    import stat
    import sys

    fake = tmp_path / "claude"
    fake.write_text(f"#!{sys.executable}\nimport json, sys\nsys.stdin.read()\nprint(json.dumps({{'type': 'result', 'is_error': False, 'result': 'OK'}}))\n")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    def put(values):  # the test app has no reload hook, so apply the saved settings the way the real one does
        r = env.c.put("/api/v1/settings", json={"values": values}, headers=H)
        assert r.status_code == 200, r.text
        env.settings.llm = load_settings(env.settings.config_path, env={}, app_settings=True).llm
        return env.c.get("/api/v1/settings", headers=H).json()

    # not installed: the card says so and the setup check fails with what to do
    r = put({"llm.provider": "claude_cli", "llm.claude_cli.command": str(tmp_path / "absent"), "llm.claude_cli.daily_limit": 2})
    assert r["claude_cli"]["mode"] == "missing" and r["claude_cli"]["daily_limit"] == 2
    chk = next(c for c in env.c.get("/api/v1/system/check", headers=H).json() if c["name"] == "Claude CLI")
    assert chk["ok"] is False and "claude_bridge.py" in chk["fix"]
    bad = env.c.post("/api/v1/settings/llm/test", headers=H).json()
    assert bad["ok"] is False
    # installed: the test button works and counts toward today's usage
    assert put({"llm.claude_cli.command": str(fake)})["claude_cli"]["mode"] == "local"
    ok = env.c.post("/api/v1/settings/llm/test", headers=H).json()
    assert {k: ok[k] for k in ("ok", "provider", "reply")} == {"ok": True, "provider": "claude_cli", "reply": "OK"}
    assert ok["claude_cli"]["used_today"] == 1 and ok["claude_cli"]["daily_limit"] == 2  # the test shows how much of today's allowance is used
    assert env.c.get("/api/v1/settings", headers=H).json()["claude_cli"]["used_today"] == 1
    env.c.post("/api/v1/settings/llm/test", headers=H)
    over = env.c.post("/api/v1/settings/llm/test", headers=H).json()  # the 3rd call exceeds the limit of 2
    assert over["ok"] is False and "daily limit" in over["error"]
    assert env.c.post("/api/v1/settings/llm/test").status_code == 401
