"""share/.env + the per-user .env: one lookup order, per-site accounts, fixed / generated passwords, and secrets that never reach an AI or a log."""
from __future__ import annotations

import json
import logging
from urllib.parse import parse_qs

import pytest

from app import user_env
from app.naukri.site_accounts import SiteAccounts
from app.user_env import UserEnv
from tests.test_agent_apply import BASE, Env, FakeLLM, _account_pages, act, fill_page_and_click, find, run


def write(p, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture()
def layers(tmp_path):
    shared, folder = tmp_path / "share.env", tmp_path / "user"
    folder.mkdir()
    return shared, folder


def test_the_lookup_order_is_real_env_then_user_file_then_shared_file_then_default(layers) -> None:
    shared, folder = layers
    write(shared, "SITE_ACCOUNT_EMAIL=shared@x.io\nSITE_ACCOUNT_PHONE=111\nGMAIL_ADDRESS=g-shared@x.io\n")
    write(folder / ".env", "SITE_ACCOUNT_EMAIL=user@x.io\nGMAIL_ADDRESS=\n")  # an empty value does not hide the shared one
    u = UserEnv(folder, shared, env={})
    assert u.get("SITE_ACCOUNT_EMAIL") == "user@x.io" and u.source("SITE_ACCOUNT_EMAIL") == "user file"
    assert u.get("SITE_ACCOUNT_PHONE") == "111" and u.source("SITE_ACCOUNT_PHONE") == "shared file"
    assert u.get("GMAIL_ADDRESS") == "g-shared@x.io"
    assert u.get("NOPE", "fallback") == "fallback" and u.source("NOPE") == ""
    real = UserEnv(folder, shared, env={"SITE_ACCOUNT_EMAIL": "real@x.io"})
    assert real.get("SITE_ACCOUNT_EMAIL") == "real@x.io" and real.source("SITE_ACCOUNT_EMAIL") == "environment"


def test_two_users_on_one_machine_do_not_share_an_account(tmp_path) -> None:
    shared = tmp_path / "share.env"
    write(shared, "SITE_ACCOUNT_EMAIL=shared@x.io\n")
    write(tmp_path / "a" / ".env", "SITE_ACCOUNT_EMAIL=a@x.io\n")
    (tmp_path / "b").mkdir()
    assert UserEnv(tmp_path / "a", shared, env={}).get("SITE_ACCOUNT_EMAIL") == "a@x.io"
    assert UserEnv(tmp_path / "b", shared, env={}).get("SITE_ACCOUNT_EMAIL") == "shared@x.io"


def test_an_edit_applies_to_the_next_lookup_without_a_restart(layers) -> None:
    shared, folder = layers
    u = UserEnv(folder, shared, env={})
    assert u.get("SITE_ACCOUNT_EMAIL") == ""
    write(folder / ".env", "SITE_ACCOUNT_EMAIL=new@x.io\n")
    assert u.get("SITE_ACCOUNT_EMAIL") == "new@x.io"


def test_host_tokens_and_candidates() -> None:
    assert user_env.host_token("careers.acme.co.in") == "CAREERS_ACME_CO_IN"
    assert user_env.host_candidates("www.jobs.acme.co.in") == ["JOBS_ACME_CO_IN", "ACME_CO_IN"]  # exact host, then its registrable domain
    assert user_env.host_candidates("acme.com") == ["ACME_COM"]


def test_per_site_credentials_are_an_existing_account_and_beat_the_stored_one(layers) -> None:
    shared, folder = layers
    write(shared, "SITE_ACCOUNT_EMAIL=me@x.io\nSITE_ACME_TEST_PASSWORD=Existing#Pw1\n")
    acc = SiteAccounts(folder, UserEnv(folder, shared, env={}))
    got = acc.get("https://jobs.acme.test/apply")
    assert got and got["source"] == "env" and got["password"] == "Existing#Pw1" and got["email"] == "me@x.io"
    write(folder / ".env", "SITE_JOBS_ACME_TEST_EMAIL=other@x.io\nSITE_JOBS_ACME_TEST_PASSWORD=Exact#Host2\n")
    assert acc.get("https://jobs.acme.test/x")["password"] == "Exact#Host2"  # the exact host beats the registrable domain
    assert acc.get("https://jobs.acme.test/x")["email"] == "other@x.io"
    acc.forget("https://jobs.acme.test/x")  # never deletes what the user configured
    assert acc.get("https://jobs.acme.test/x")["password"] == "Exact#Host2"
    assert acc.get("https://other.test/x") is None


def test_new_accounts_use_the_configured_email_fixed_password_username_and_phone(layers) -> None:
    shared, folder = layers
    write(shared, "SITE_ACCOUNT_EMAIL=acct@x.io\nSITE_ACCOUNT_PASSWORD=Fixed#Pw99\nSITE_ACCOUNT_USERNAME=sadan\nSITE_ACCOUNT_PHONE=9999999999\n")
    acc = SiteAccounts(folder, UserEnv(folder, shared, env={})).create("https://careers.new.test/x", "profile@x.io")
    assert acc == {"email": "acct@x.io", "password": "Fixed#Pw99", "username": "sadan", "phone": "9999999999"}
    assert ((folder / "site_accounts.json").stat().st_mode & 0o777) == 0o600
    assert json.loads((folder / "site_accounts.json").read_text())["careers.new.test"]["password"] == "Fixed#Pw99"  # saved


def test_without_any_setting_the_profile_email_and_a_generated_password_are_used(tmp_path) -> None:
    folder = tmp_path / "u"
    acc = SiteAccounts(folder, UserEnv(folder, tmp_path / "none.env", env={})).create("https://a.test/x", "profile@x.io")
    assert acc["email"] == "profile@x.io" and len(acc["password"]) == 16 and "username" not in acc


def test_share_env_only_fills_the_ai_options_and_never_overrides_the_real_environment(tmp_path, monkeypatch) -> None:
    f = tmp_path / "share.env"
    write(f, "LLM_PROVIDER=openai\nCLAUDE_DAILY_LIMIT=300\nOPENAI_API_KEY=sk-from-file\nGROQ_API_KEY=gk-from-file\nSITE_ACCOUNT_PASSWORD=nope\nHOME=/evil\n")
    env = {"SHARED_ENV_FILE": str(f), "GROQ_API_KEY": "gk-real"}
    names = user_env.load_shared_into_environ(env)
    assert sorted(names) == ["CLAUDE_DAILY_LIMIT", "LLM_PROVIDER", "OPENAI_API_KEY"]
    assert env["GROQ_API_KEY"] == "gk-real" and "SITE_ACCOUNT_PASSWORD" not in env and "HOME" not in env


def test_load_settings_reads_the_ai_options_from_share_env_and_the_ui_still_wins(tmp_path, monkeypatch) -> None:
    from app import app_settings as ui
    from app.config import load_settings
    f = tmp_path / "share.env"
    write(f, "LLM_PROVIDER=openai\nCLAUDE_DAILY_LIMIT=300\nOPENAI_API_KEY=sk-from-file\n")
    for n in ("LLM_PROVIDER", "CLAUDE_DAILY_LIMIT", "OPENAI_API_KEY"):
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("SHARED_ENV_FILE", str(f))
    monkeypatch.setenv("NA_STORAGE__DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    s = load_settings()
    assert s.llm.provider == "openai" and s.llm.claude_cli.daily_limit == 300
    ui.save(tmp_path / "data", {"llm.provider": "gemini", "llm.claude_cli.daily_limit": 120})
    s2 = load_settings()
    assert s2.llm.provider == "gemini" and s2.llm.claude_cli.daily_limit == 120  # what the user saved on the Settings page wins


def test_a_signup_uses_the_configured_email_and_fixed_password_and_no_secret_reaches_a_prompt_or_a_log(data, repo, tmp_path, caplog, monkeypatch) -> None:
    caplog.set_level(logging.DEBUG)
    shared = tmp_path / "share.env"
    write(shared, "SITE_ACCOUNT_EMAIL=accounts.only@example.org\nSITE_ACCOUNT_PASSWORD=Fixed#Secret77\n")
    monkeypatch.setenv("SHARED_ENV_FILE", str(shared))
    for n in ("SITE_ACCOUNT_EMAIL", "SITE_ACCOUNT_PASSWORD"):
        monkeypatch.delenv(n, raising=False)
    seen: dict = {}

    def do_signup(body):
        seen["signup"] = parse_qs(body)
        return "/login"

    def do_login(body):
        seen["login"] = parse_qs(body)
        return "/form"
    llm = FakeLLM([
        lambda p: {"actions": [act("fill", id=find(p, "^email"), value="{{EMAIL}}"), act("fill", id=find(p, "^password"), value="{{NEW_PASSWORD}}"),
                               act("fill", id=find(p, "confirm"), value="{{NEW_PASSWORD}}"), act("click", id=find(p, "create account", ("button",)))]},
        lambda p: {"actions": [act("fill", id=find(p, "email"), value="{{EMAIL}}"), act("fill", id=find(p, "password"), value="{{PASSWORD}}"),
                               act("click", id=find(p, "sign in", ("button",)))]},
        fill_page_and_click("submit"),
    ])
    e = Env(repo, data, tmp_path, llm)
    res, _ = run(e.run(_account_pages(), start="/signup", posts={"/do-signup": do_signup, "/do-login": do_login}))
    assert res.status == "applied", res.reason
    assert seen["signup"]["e"] == ["accounts.only@example.org"] and seen["signup"]["p"] == ["Fixed#Secret77"]  # typed by the program
    assert seen["login"]["p"] == ["Fixed#Secret77"] and seen["login"]["e"] == ["accounts.only@example.org"]
    transcript = (e.folder / "agent_apply" / "transcripts" / "1.jsonl").read_text()
    blob = "\n".join(llm.agent_prompts) + caplog.text + transcript
    for secret in ("Fixed#Secret77", "accounts.only@example.org"):
        assert secret not in blob, f"{secret} leaked to a prompt, log or transcript"


def test_an_existing_account_for_the_site_signs_in_instead_of_creating_one(data, repo, tmp_path, caplog, monkeypatch) -> None:
    caplog.set_level(logging.DEBUG)
    shared = tmp_path / "share.env"
    write(shared, "SITE_ACME_TEST_EMAIL=old.account@example.org\nSITE_ACME_TEST_PASSWORD=Existing#Pw55\n")
    monkeypatch.setenv("SHARED_ENV_FILE", str(shared))
    seen: dict = {}

    def do_login(body):
        seen["login"] = parse_qs(body)
        return "/form"
    llm = FakeLLM([
        lambda p: {"actions": [act("fill", id=find(p, "email"), value="{{EMAIL}}"), act("fill", id=find(p, "password"), value="{{PASSWORD}}"),
                               act("click", id=find(p, "sign in", ("button",)))]},
        fill_page_and_click("submit"),
    ])
    e = Env(repo, data, tmp_path, llm)
    res, _ = run(e.run(_account_pages(), posts={"/do-login": do_login}))
    assert res.status == "applied", res.reason
    assert seen["login"]["e"] == ["old.account@example.org"] and seen["login"]["p"] == ["Existing#Pw55"]
    assert not (e.folder / "site_accounts.json").exists()  # nothing was created
    assert "Existing#Pw55" not in "\n".join(llm.agent_prompts) + caplog.text
    assert BASE


def test_share_env_example_lists_every_documented_setting_and_real_env_files_stay_out_of_git_and_the_image() -> None:
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    ex = (root / "share" / ".env.example").read_text()
    for key in ("SITE_ACCOUNT_EMAIL", "SITE_ACCOUNT_PASSWORD", "SITE_ACCOUNT_USERNAME", "SITE_ACCOUNT_PHONE", "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD", "LLM_PROVIDER",
                "CLAUDE_DAILY_LIMIT", "OPENAI_API_KEY", "GROQ_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"):
        assert f"\n{key}=" in ex, key
    assert "SITE_<HOST>" in ex or "SITE_ACME_COM_EMAIL" in ex  # the per-site override is explained
    assert all(not ln.split("=", 1)[1].strip() for ln in ex.splitlines() if ln and not ln.startswith("#") and "=" in ln)  # no real values in the template
    gi, di = (root / ".gitignore").read_text().split(), (root / ".dockerignore").read_text().split()
    assert ".env" in gi and "!.env.example" in gi and ".env" in di and "!.env.example" in di
    assert "env_file" in (root / "share" / "docker-compose.yml").read_text() and "./.env" in (root / "share" / "docker-compose.yml").read_text()
    assert "./share:/app/share" in (root / "docker-compose.yml").read_text()  # the shared file reaches the container
    assert "/app/share/.env" in (root / "launcher" / "naukri-agent.sh").read_text() and "/app/share/.env" in (root / "launcher" / "naukri-agent.ps1").read_text()
