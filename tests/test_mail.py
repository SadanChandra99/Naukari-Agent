"""Reading verification links and one-time codes from the user's mailbox: extraction, freshness, preference, IMAP read-only, and the two flows
(rule engine and AI agent) against fake company sites. No real mailbox, no network."""
from __future__ import annotations

import asyncio
import imaplib
import logging
import time
from email.message import EmailMessage
from email.utils import format_datetime
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs

import pytest

from app.config import AgentApplyCfg
from app.mail import MailError, MailReader, method_for, reader_for
from app.mail.extract import MailMessage, extract_otp, pick_link, relevance
from app.mail.imap import ImapReader, parse
from app.teach import mailbox
from tests.test_agent_apply import BASE, Env, FakeLLM, _post_form, act, fill_page_and_click, find, run
from tests.test_external_apply import FORM


# ---- extraction (pure) -------------------------------------------------------------------------- #
@pytest.mark.parametrize("subject,body,code", [
    ("Your verification code", "Your verification code is 482913. It expires in 10 minutes.", "482913"),
    ("Sign in", "Use code 7391 to sign in", "7391"),
    ("OTP", "Your OTP - 4821 (valid 5 min). Do not share it.", "4821"),
    ("Confirm", "Enter this code: 123 456 to continue", "123456"),
    ("G-557744 is your Google verification code", "", "557744"),
    ("Welcome", "Your one-time passcode: A7K9Q2", "A7K9Q2"),
    ("Hello", "Copyright 2026 Acme Inc. Thanks for joining. Order 20260101", ""),
    ("Hello", "Your code is on its way. Call 080-4455-6677", ""),
])
def test_codes_are_found_next_to_code_words_and_years_are_never_codes(subject, body, code) -> None:
    assert extract_otp(subject, body) == code


def test_the_verify_link_is_picked_and_unsubscribe_links_never_are() -> None:
    links = [("Unsubscribe", "https://x.test/unsubscribe?id=1"), ("Privacy", "https://x.test/privacy"),
             ("Verify my email", "https://careers.acme.test/verify?token=abc"), ("Home", "https://acme.test")]
    assert pick_link(links) == "https://careers.acme.test/verify?token=abc"
    assert pick_link([("Unsubscribe", "https://x.test/unsubscribe")]) == ""


def test_mail_from_the_site_ranks_above_other_mail() -> None:
    site = MailMessage(sender="no-reply@acme.com", subject="Your code", body="123456")
    other = MailMessage(sender="alerts@bank.example", subject="Your code", body="999999")
    assert relevance(site, "careers.acme.com Acme") == 2 and relevance(other, "careers.acme.com Acme") == 0


# ---- the reader base: freshness, preference, polling, resend --------------------------------------- #
class Fake(MailReader):
    name = "fake"

    def __init__(self, rounds, **kw) -> None:
        super().__init__(poll_seconds=0.05, **kw)
        self.rounds, self.asked = list(rounds), []

    async def fetch(self, hint, since):
        self.asked.append((hint, since))
        return self.rounds.pop(0) if len(self.rounds) > 1 else (self.rounds[0] if self.rounds else [])

    async def status(self) -> str:
        return "connected"


def msg(code="111111", sender="no-reply@acme.com", received=0.0, subject="Your verification code", **kw) -> MailMessage:
    return MailMessage(sender=sender, subject=subject, received=received, body=f"Your verification code is {code}", **kw)


def test_a_stale_email_is_never_used() -> None:
    now = time.time()
    r = Fake([[msg("111111", received=now - 3600)]])
    assert run(r.find_otp("acme.com", now - 10, wait_s=0.2)) == ""  # an hour old: ignored, nothing else arrived
    r2 = Fake([[msg("111111", received=now - 3600), msg("222222", received=now - 2)]])
    assert run(r2.find_otp("acme.com", now - 10, wait_s=0.2)) == "222222"


def test_the_site_mail_wins_over_a_newer_unrelated_mail() -> None:
    now = time.time()
    r = Fake([[msg("999999", sender="alerts@bank.example", received=now - 1), msg("123456", received=now - 5)]])
    assert run(r.find_otp("careers.acme.com Acme", now - 30, wait_s=0.2)) == "123456"


def test_it_polls_until_the_mail_arrives_and_asks_for_a_resend_once() -> None:
    now = time.time()
    resends = []

    async def resend() -> bool:
        resends.append(1)
        return True
    r = Fake([[], [], [], [msg("654321", received=time.time() + 5)]])
    assert run(r.find_otp("acme.com", now, wait_s=3, resend=resend)) == "654321"
    assert len(resends) <= 1
    r2 = Fake([[]])
    assert run(r2.find_otp("acme.com", now, wait_s=0.6, resend=resend)) == "" and len(resends) <= 2  # never more than once per wait


def test_a_mail_with_no_obvious_code_is_read_by_the_ai_from_a_redacted_snippet_and_only_a_real_code_is_accepted() -> None:
    seen = []

    class LLM:
        def usable(self, purpose=""):  # noqa: ANN001, ANN201
            return ""

        async def complete(self, system, prompt, **k):  # noqa: ANN001, ANN003
            seen.append(prompt)
            return '{"code": "Q7X4Z"}'
    odd = MailMessage(sender="hr@acme.com", subject="Welcome", body="Hi me@private.example, enter Q7X4Z at https://acme.com/v?t=secret to continue", received=time.time())
    r = Fake([[odd]], llm=LLM())
    assert run(r.find_otp("acme.com", time.time() - 10, wait_s=0.2)) == "Q7X4Z"
    assert "me@private.example" not in seen[0] and "secret" not in seen[0] and "[email]" in seen[0] and "[link]" in seen[0]

    class Liar(LLM):
        async def complete(self, system, prompt, **k):  # noqa: ANN001, ANN003
            return '{"code": "999999"}'  # a code that is not in the mail
    assert run(Fake([[odd]], llm=Liar()).find_otp("acme.com", time.time() - 10, wait_s=0.2)) == ""


# ---- IMAP: read-only, stdlib ------------------------------------------------------------------------ #
def raw_mail(subject, body, when, sender="Acme <no-reply@acme.com>") -> bytes:
    m = EmailMessage()
    m["From"], m["Subject"], m["Date"] = sender, subject, format_datetime(when)
    m.set_content(body)
    return m.as_bytes()


class FakeImap:
    log: list = []
    password_ok = True

    def __init__(self, host, port=993, timeout=0) -> None:  # noqa: ANN001
        self.store = {'"[Gmail]/All Mail"': [raw_mail("Old", "Your verification code is 000000", datetime.now(timezone.utc) - timedelta(hours=5)),
                                              raw_mail("Verify", "Your verification code is 424242. Visit <https://careers.acme.com/verify?t=1>",
                                                       datetime.now(timezone.utc) - timedelta(seconds=20))],
                      '"[Gmail]/Spam"': [raw_mail("Code", "Your code: 313131", datetime.now(timezone.utc) - timedelta(seconds=5), "x@acme.com")]}
        self.cur = ""

    def login(self, u, p):  # noqa: ANN001, ANN201
        FakeImap.log.append(("login", u))
        if not FakeImap.password_ok:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def select(self, folder, readonly=False):  # noqa: ANN001, ANN201
        FakeImap.log.append(("select", folder, readonly))
        self.cur = folder
        return ("OK", [b"1"]) if folder in self.store else ("NO", [])

    def search(self, charset, *crit):  # noqa: ANN001, ANN002, ANN201
        FakeImap.log.append(("search", *crit))
        return "OK", [b" ".join(str(i + 1).encode() for i in range(len(self.store[self.cur])))]

    def fetch(self, i, what):  # noqa: ANN001, ANN201
        FakeImap.log.append(("fetch", what))
        raw = self.store[self.cur][int(i) - 1]
        return "OK", [(b'1 (INTERNALDATE "01-Jan-2030 00:00:00 +0000" BODY[] {1}', raw), b")"]

    def logout(self):  # noqa: ANN201
        FakeImap.log.append(("logout",))


@pytest.fixture()
def imap(monkeypatch):
    FakeImap.log, FakeImap.password_ok = [], True
    monkeypatch.setattr(imaplib, "IMAP4_SSL", FakeImap)
    return FakeImap


def test_imap_is_read_only_filters_by_time_and_reads_spam_too(imap) -> None:
    r = ImapReader("me@gmail.example", "abcd efgh ijkl mnop", poll_seconds=0.05)
    got = run(r.find_otp("careers.acme.com Acme", time.time() - 60, wait_s=1))
    assert got in ("424242", "313131")  # both are newer than 60 s; the 5-hours-old "000000" is never used
    assert ("select", '"[Gmail]/Spam"', True) in imap.log and ("select", '"[Gmail]/All Mail"', True) in imap.log
    assert all(entry[2] for entry in imap.log if entry[0] == "select")  # every folder opened read-only
    assert all("PEEK" in e[1] for e in imap.log if e[0] == "fetch")  # nothing is marked as read
    assert not [e for e in imap.log if e[0] in ("store", "expunge", "delete", "copy", "append")]  # never changes the mailbox
    assert "000000" not in str(run(r.fetch("x", time.time() - 60)))


def test_a_wrong_app_password_is_a_clear_error_and_status_says_expired(imap) -> None:
    imap.password_ok = False
    r = ImapReader("me@gmail.example", "wrong", poll_seconds=0.05)
    with pytest.raises(MailError, match="refused the sign-in"):
        run(r.fetch("", time.time() - 60))
    assert run(r.status()) == "expired"


def test_imap_message_parsing_extracts_links_and_text() -> None:
    html = EmailMessage()
    html["From"], html["Subject"], html["Date"] = "Acme <a@acme.com>", "Verify", format_datetime(datetime.now(timezone.utc))
    html.set_content("plain")
    html.add_alternative('<p>Hi</p><a href="https://careers.acme.com/verify?a=1&amp;b=2">Verify my email</a>', subtype="html")
    got = parse(html.as_bytes())
    assert got.subject == "Verify" and ("Verify my email", "https://careers.acme.com/verify?a=1&b=2") in got.links


# ---- which reader, and Gmail status -------------------------------------------------------------------- #
def test_reader_selection_and_gmail_status(tmp_path) -> None:
    folder = tmp_path / "u"
    folder.mkdir()
    from app.user_env import UserEnv
    env = UserEnv(folder, tmp_path / "none", env={})
    assert reader_for(folder, object(), env=env) is None and method_for(folder, env) == "" and mailbox.gmail_status(folder) == "not_connected"
    (folder / "gmail_state.json").write_text("{}")
    assert mailbox.gmail_status(folder) == "connected" and method_for(folder, env) == "browser"
    assert reader_for(folder, None, env=env) is None  # the browser way needs a browser
    assert reader_for(folder, object(), env=env).name == "browser"
    mailbox.mark_expired(folder)
    assert mailbox.gmail_status(folder) == "expired"
    mailbox.clear_expired(folder)
    (folder / ".env").write_text("GMAIL_ADDRESS=me@gmail.example\nGMAIL_APP_PASSWORD=abcdefghijklmnop\n")
    assert reader_for(folder, None, env=env).name == "imap" and method_for(folder, env) == "imap"  # an app password wins and needs no browser


# ---- the flows, against fake company sites -------------------------------------------------------------- #
OTP_PAGE = (_post_form("/do-otp") + "<p>Enter the verification code we sent to your email</p>"
            '<input id=otp name=otp placeholder="Verification code" autocomplete="one-time-code"><button type=submit>Verify</button></form>')
SPLIT_PAGE = (_post_form("/do-otp") + "<p>Enter the 6-digit code we sent you</p>"
              + "".join(f'<input name=d{i} maxlength=1 inputmode=numeric class=d>' for i in range(6))
              + '<button type=submit>Verify</button></form>'
              "<script>const b=[...document.querySelectorAll('.d')];b.forEach((e,i)=>e.addEventListener('input',()=>{if(e.value&&b[i+1])b[i+1].focus()}))</script>")


class FakeMail(MailReader):
    name = "fake"

    def __init__(self, otp="", link="", link_msg=None, error=None, wait_error="") -> None:
        super().__init__(poll_seconds=0.05)
        self.otp, self.link, self.link_msg, self.error, self.calls = otp, link, link_msg, error, []

    async def fetch(self, hint, since):
        return []

    async def status(self) -> str:
        return "connected"

    async def find_otp(self, hint, since, wait_s=120, resend=None):
        self.calls.append(("otp", hint, since, wait_s))
        if self.error:
            raise self.error
        return self.otp

    async def find_verification_link(self, hint, since, wait_s=120):
        self.calls.append(("link", hint, since, wait_s))
        return self.link, self.link_msg


@pytest.fixture()
def use_reader(monkeypatch):
    def install(reader):
        monkeypatch.setattr("app.naukri.email_challenge.reader_for", lambda folder, browser, llm=None, env=None: reader)
        return reader
    return install


def otp_site(code="482913"):
    got = {}

    def do_otp(body):
        q = parse_qs(body)
        got["value"] = "".join(v[0] for k, v in sorted(q.items()) if k.startswith("d")) if "otp" not in q else q["otp"][0]
        return "/form" if got["value"] == code else "/apply"
    return got, do_otp


def test_rules_engine_reads_the_code_from_the_mailbox_and_types_it(data, repo, tmp_path, use_reader, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    got, do_otp = otp_site()
    reader = use_reader(FakeMail(otp="482913"))
    e = Env(repo, data, tmp_path, FakeLLM([]), mode="rules")
    t0 = time.time()
    res, _ = run(e.run({"/apply": OTP_PAGE, "/form": FORM}, posts={"/do-otp": do_otp}))
    assert res.status == "applied", res.reason
    assert got["value"] == "482913"
    kind, hint, since, wait = reader.calls[0]
    assert kind == "otp" and "jobs.acme.test" in hint and "Acme" in hint  # the site and the company name help pick the right mail
    assert t0 - 15 <= since <= time.time() and wait == 120  # only mail from just before this job counts
    assert "482913" not in caplog.text  # never logged


def test_a_code_split_into_one_box_per_digit_is_typed_digit_by_digit(data, repo, tmp_path, use_reader) -> None:
    got, do_otp = otp_site()
    use_reader(FakeMail(otp="482913"))
    e = Env(repo, data, tmp_path, FakeLLM([]), mode="rules")
    res, _ = run(e.run({"/apply": SPLIT_PAGE, "/form": FORM}, posts={"/do-otp": do_otp}))
    assert res.status == "applied", res.reason
    assert got["value"] == "482913"


def test_gmail_not_connected_stops_with_needs_review_and_a_notification_never_a_guess(data, repo, tmp_path, use_reader) -> None:
    use_reader(None)
    e = Env(repo, data, tmp_path, FakeLLM([]), mode="rules")
    res, _ = run(e.run({"/apply": OTP_PAGE, "/form": FORM}, posts={"/do-otp": lambda b: "/apply"}))
    assert res.status == "needs_review" and "mailbox is not connected" in res.reason and "Connect Gmail" in res.reason
    assert e.notes.sent  # the user is told, with the job link


def test_no_email_in_time_stops_with_needs_review(data, repo, tmp_path, use_reader) -> None:
    use_reader(FakeMail(otp=""))
    e = Env(repo, data, tmp_path, FakeLLM([]), mode="rules", cfg=AgentApplyCfg(mail_wait_seconds=5))
    res, _ = run(e.run({"/apply": OTP_PAGE}, posts={"/do-otp": lambda b: "/apply"}))
    assert res.status == "needs_review" and "no email with a verification code arrived within 5s" in res.reason


def test_an_unreadable_mailbox_is_reported_not_crashed(data, repo, tmp_path, use_reader) -> None:
    use_reader(FakeMail(error=MailError("the saved Gmail session expired: connect Gmail again")))
    e = Env(repo, data, tmp_path, FakeLLM([]), mode="rules")
    res, _ = run(e.run({"/apply": OTP_PAGE}, posts={"/do-otp": lambda b: "/apply"}))
    assert res.status == "needs_review" and "session expired" in res.reason


def test_a_wrong_code_is_tried_twice_at_most(data, repo, tmp_path, use_reader) -> None:
    reader = use_reader(FakeMail(otp="000000"))
    e = Env(repo, data, tmp_path, FakeLLM([]), mode="rules")
    res, _ = run(e.run({"/apply": OTP_PAGE}, posts={"/do-otp": lambda b: "/apply"}))
    assert res.status == "needs_review" and "did not accept the verification code" in res.reason
    assert len(reader.calls) == 2


VERIFY_PAGE = '<h2>Verify your email</h2><p>We have sent you a verification link. Check your inbox to continue.</p>'


def test_the_verification_link_is_opened_in_a_new_tab_and_the_application_continues(data, repo, tmp_path, use_reader) -> None:
    pages = {"/apply": VERIFY_PAGE, "/verified": FORM}
    reader = use_reader(FakeMail(link=BASE + "/verified?t=1"))
    e = Env(repo, data, tmp_path, FakeLLM([]), mode="rules")
    res, _ = run(e.run(pages))
    assert res.status == "applied", res.reason
    assert reader.calls[0][0] == "link"


def test_a_verification_link_that_does_not_belong_to_the_site_is_not_opened(data, repo, tmp_path, use_reader) -> None:
    hits: list = []
    evil = MailMessage(sender="spam@elsewhere.example", subject="Verify", body="x", links=[("Verify", "https://evil.example/steal?t=1")])
    use_reader(FakeMail(link="https://evil.example/steal?t=1", link_msg=evil))
    e = Env(repo, data, tmp_path, FakeLLM([]), mode="rules")
    res, _ = run(e.run({"/apply": VERIFY_PAGE}, hits=hits))
    assert res.status == "needs_review" and "verified" in res.reason
    assert "evil.example" not in hits  # the link was never opened


def test_the_agent_reads_the_code_itself_before_asking_the_model_and_the_model_never_sees_it(data, repo, tmp_path, use_reader, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    got, do_otp = otp_site()
    use_reader(FakeMail(otp="482913"))
    llm = FakeLLM([fill_page_and_click("submit")])
    e = Env(repo, data, tmp_path, llm, mode="agent")
    res, _ = run(e.run({"/apply": OTP_PAGE, "/form": FORM}, posts={"/do-otp": do_otp}))
    assert res.status == "applied", res.reason
    assert got["value"] == "482913" and llm.calls == 1  # the code step cost no AI call at all
    transcript = (e.folder / "agent_apply" / "transcripts" / "1.jsonl").read_text()
    assert "482913" not in "\n".join(llm.agent_prompts) + caplog.text + transcript


def test_the_otp_placeholder_and_the_email_actions_are_in_the_vocabulary_and_never_show_the_code(data, repo, tmp_path, use_reader, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    # a page the code detector does not recognise (no "code" wording at all), so the MODEL has to ask for it
    page = (_post_form("/do-otp") + '<label for=t>Token from your inbox *</label><input id=t name=otp required><button type=submit>Go</button></form>')
    got = {}

    def do_otp(body):
        got["value"] = parse_qs(body)["otp"][0]
        return "/form"
    use_reader(FakeMail(otp="482913"))
    llm = FakeLLM([lambda p: {"actions": [act("fill", id=find(p, "token"), value="{{OTP}}"), act("click", id=find(p, "go", ("button",)))]},
                   fill_page_and_click("submit")])
    e = Env(repo, data, tmp_path, llm, mode="agent")
    res, _ = run(e.run({"/apply": page, "/form": FORM}, posts={"/do-otp": do_otp}))
    assert res.status == "applied", res.reason
    assert got["value"] == "482913"
    transcript = (e.folder / "agent_apply" / "transcripts" / "1.jsonl").read_text()
    assert "482913" not in "\n".join(llm.agent_prompts) + caplog.text + transcript  # typed locally; the model only saw "the value is hidden"


def test_the_email_actions_are_validated_like_every_other_action() -> None:
    from app.agent_apply.actions import ActionError, parse_actions
    from app.agent_apply.observer import Snapshot
    snap = Snapshot(url=BASE, title="", text="", fields=[{"id": "4", "type": "text", "label": "Code"}], clickables=[], errors=[], tabs=[BASE], digest="d")
    ok = parse_actions({"actions": [{"action": "read_email_otp", "args": {"id": "4"}}, {"action": "open_email_verification_link", "args": {}}]}, snap, 5)
    assert [a.name for a in ok] == ["read_email_otp", "open_email_verification_link"]
    with pytest.raises(ActionError, match="no element with id"):
        parse_actions({"actions": [{"action": "read_email_otp", "args": {"id": "99"}}]}, snap, 5)
    with pytest.raises(ActionError, match="unknown action"):
        parse_actions({"actions": [{"action": "send_email", "args": {}}]}, snap, 5)
    assert asyncio  # keep the import used
