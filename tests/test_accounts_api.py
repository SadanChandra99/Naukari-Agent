"""Edit-user page back end: company-site account details (per-user .env, secrets write-only), Gmail status and 'Test Gmail' (subject / sender only)."""
from __future__ import annotations

import time

from app.mail import MailReader
from app.mail.extract import MailMessage
from tests.test_api_v1 import H, add_user, env  # noqa: F401 - env is a fixture


def folder(env, name):  # noqa: ANN001, ANN201
    return env.profiles / name


def test_account_details_are_saved_in_the_users_private_env_and_secrets_never_come_back(env) -> None:
    add_user(env, "ann")
    r = env.c.put("/api/v1/profiles/ann/accounts", headers=H, json={
        "values": {"SITE_ACCOUNT_EMAIL": "ann.jobs@example.org", "SITE_ACCOUNT_PHONE": "9999999999", "GMAIL_ADDRESS": "ann@gmail.example"},
        "secrets": {"SITE_ACCOUNT_PASSWORD": "Fixed#Pw1234", "GMAIL_APP_PASSWORD": "abcdefghijklmnop"}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["values"]["SITE_ACCOUNT_EMAIL"] == "ann.jobs@example.org" and body["secrets"] == {"SITE_ACCOUNT_PASSWORD": True, "GMAIL_APP_PASSWORD": True}
    assert "Fixed#Pw1234" not in r.text and "abcdefghijklmnop" not in r.text
    assert "Fixed#Pw1234" not in env.c.get("/api/v1/profiles/ann/accounts", headers=H).text
    envfile = folder(env, "ann") / ".env"
    text = envfile.read_text()
    assert "NAUKRI_EMAIL=ann@x.com" in text and "SITE_ACCOUNT_EMAIL=ann.jobs@example.org" in text and "Fixed#Pw1234" in text  # logins kept, details added
    assert (envfile.stat().st_mode & 0o777) == 0o600
    assert env.c.get("/api/v1/profiles/ann/accounts", headers=H).json()["sources"]["SITE_ACCOUNT_EMAIL"] == "user file"


def test_an_empty_value_removes_it_and_an_empty_secret_keeps_what_is_saved(env) -> None:
    add_user(env, "bo")
    put = lambda **k: env.c.put("/api/v1/profiles/bo/accounts", headers=H, json=k)  # noqa: E731
    put(values={"SITE_ACCOUNT_EMAIL": "bo@example.org"}, secrets={"SITE_ACCOUNT_PASSWORD": "Keep#Me123"})
    r = put(values={"SITE_ACCOUNT_EMAIL": ""}, secrets={"SITE_ACCOUNT_PASSWORD": ""})
    assert r.json()["values"]["SITE_ACCOUNT_EMAIL"] == "" and r.json()["secrets"]["SITE_ACCOUNT_PASSWORD"] is True
    assert "SITE_ACCOUNT_EMAIL" not in (folder(env, "bo") / ".env").read_text()
    r = put(clear=["SITE_ACCOUNT_PASSWORD"])
    assert r.json()["secrets"]["SITE_ACCOUNT_PASSWORD"] is False
    assert "NAUKRI_PASSWORD" in (folder(env, "bo") / ".env").read_text()  # the Naukri login is never touched


def test_bad_account_input_is_rejected(env) -> None:
    add_user(env, "cy")
    for body in ({"values": {"NAUKRI_PASSWORD": "x"}}, {"values": {"SITE_ACCOUNT_EMAIL": "not-an-email"}}, {"secrets": {"GMAIL_APP_PASSWORD": "a\nb"}},
                 {"values": {"SITE_ACCOUNT_PHONE": "9" * 300}}, {"clear": ["NAUKRI_EMAIL"]}):
        assert env.c.put("/api/v1/profiles/cy/accounts", headers=H, json=body).status_code == 422, body
    assert env.c.put("/api/v1/profiles/nobody/accounts", headers=H, json={}).status_code == 404


def test_gmail_status_covers_not_connected_connected_and_expired(env) -> None:
    add_user(env, "di")
    g = lambda: env.c.get("/api/v1/profiles/di/gmail", headers=H).json()  # noqa: E731
    assert g() == {"connected": False, "status": "not_connected", "method": ""}
    (folder(env, "di") / "gmail_state.json").write_text("{}")
    assert g() == {"connected": True, "status": "connected", "method": "browser"}
    (folder(env, "di") / "gmail_expired").write_text("1")
    assert g()["status"] == "expired"
    card = [c for c in env.c.get("/api/v1/profiles", headers=H).json() if c["name"] == "di"][0]
    assert card["gmail"] == {"status": "expired", "method": "browser"} and card["gmail_connected"] is True
    env.c.put("/api/v1/profiles/di/accounts", headers=H, json={"values": {"GMAIL_ADDRESS": "di@gmail.example"}, "secrets": {"GMAIL_APP_PASSWORD": "abcdefghijklmnop"}})
    assert g()["method"] == "imap"  # an app password is the preferred way


def test_test_gmail_without_gmail_says_so(env) -> None:
    add_user(env, "ed")
    r = env.c.post("/api/v1/profiles/ed/test-gmail", headers=H).json()
    assert r["ok"] is False and r["status"] == "not_connected"


def test_test_gmail_returns_only_subject_and_sender(env, monkeypatch) -> None:
    add_user(env, "fay")
    env.c.put("/api/v1/profiles/fay/accounts", headers=H, json={"values": {"GMAIL_ADDRESS": "fay@gmail.example"}, "secrets": {"GMAIL_APP_PASSWORD": "abcdefghijklmnop"}})

    class R(MailReader):
        name = "fake"

        async def fetch(self, hint, since):
            return [MailMessage(sender="no-reply@acme.com", subject="Your code is 123456", received=time.time(), body="SECRET BODY 123456 https://x.test/t?k=1")]

        async def status(self):
            return "connected"
    monkeypatch.setattr("app.mail.reader_for", lambda folder, browser=None, llm=None, env=None: R())
    r = env.c.post("/api/v1/profiles/fay/test-gmail", headers=H)
    assert r.json()["ok"] is True and r.json()["latest"] == {"subject": "Your code is 123456", "sender": "no-reply@acme.com"}
    assert "SECRET BODY" not in r.text and "x.test" not in r.text  # the body of an email is never returned


def test_test_gmail_reports_a_refused_app_password(env, monkeypatch) -> None:
    from app.mail import MailError
    add_user(env, "gus")
    env.c.put("/api/v1/profiles/gus/accounts", headers=H, json={"values": {"GMAIL_ADDRESS": "gus@gmail.example"}, "secrets": {"GMAIL_APP_PASSWORD": "abcdefghijklmnop"}})

    class R(MailReader):
        name = "fake"

        async def fetch(self, hint, since):
            raise MailError("Gmail refused the sign-in: check GMAIL_ADDRESS and the 16-letter app password")

        async def status(self):
            return "expired"
    monkeypatch.setattr("app.mail.reader_for", lambda folder, browser=None, llm=None, env=None: R())
    r = env.c.post("/api/v1/profiles/gus/test-gmail", headers=H).json()
    assert r["ok"] is False and "refused the sign-in" in r["error"] and "abcdefghijklmnop" not in str(r)
