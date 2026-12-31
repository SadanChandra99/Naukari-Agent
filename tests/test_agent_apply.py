"""The AI agent for company sites (app/agent_apply), driven by a scripted fake LLM against fake employer sites in real Chromium.

No network and no real LLM: pages are served through Playwright routes (https://jobs.acme.test/...), the 'LLM' is a list of scripted replies.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re

import pytest

from app.agent_apply import guards
from app.agent_apply.actions import ActionError, parse_actions
from app.agent_apply.observer import Snapshot
from app.ai.provider import LLMProvider, NullProvider
from app.ai.qa_agent import QAAgent
from app.config import AgentApplyCfg, BrowserCfg, QACfg
from app.errors import LLMUnavailable
from app.jobs import JobPosting
from app.naukri.external_apply import ExternalApplier
from app.naukri.site_accounts import SiteAccounts
from tests.test_external_apply import FORM

pw_mod = pytest.importorskip("playwright.async_api")
BASE = "https://jobs.acme.test"


# ---------------------------------------------------------------- fakes ---------------------------------------------------------------- #
class FakeLLM(LLMProvider):
    """Agent calls (recognised by the system prompt) pop the script; the Q&A path gets 'not answerable' so facts come only from the profile."""
    name = "fake"

    def __init__(self, script=()) -> None:
        self.script, self.agent_prompts, self.qa_calls = list(script), [], 0

    async def complete(self, system, prompt, **kw):
        if not system.startswith("You operate a web browser"):
            self.qa_calls += 1
            return '{"answerable": false, "confidence": 0}'
        self.agent_prompts.append(prompt)
        if not self.script:
            raise AssertionError("the agent asked the LLM more often than the test scripted")
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        out = step(prompt) if callable(step) else step
        return out if isinstance(out, str) else json.dumps(out)

    @property
    def calls(self) -> int:
        return len(self.agent_prompts)


class Notes:
    def __init__(self) -> None:
        self.sent: list[tuple] = []

    async def notify(self, *a, **k):
        self.sent.append(a)


def act(name, **args):
    return {"action": name, "args": args}


def elements(prompt: str) -> list[tuple[str, str, str]]:
    page = prompt.split("CURRENT PAGE:")[-1]
    return re.findall(r'^\[(\d+)\] (\S+) "(.*?)"', page, re.M)


def find(prompt: str, label_rx: str, kinds=None) -> str:
    for i, kind, label in elements(prompt):
        if re.search(label_rx, label, re.I) and (kinds is None or kind in kinds):
            return i
    raise AssertionError(f"no element like {label_rx!r} in the snapshot:\n{prompt.split('CURRENT PAGE:')[-1][:1500]}")


def fill_page_and_click(button_rx: str):
    """Reply: fill every field of the page, attach the CV, tick the consent boxes, press the button."""
    def reply(p):
        acts = []
        for i, kind, _label in elements(p):
            if kind == "file":
                acts.append(act("upload_resume", id=i))
            elif kind == "checkbox":
                acts.append(act("check", id=i, checked=True))
            elif kind in ("text", "email", "tel", "url", "select", "radio-group", "textarea", "number", "date"):
                acts.append(act("fill", id=i, value="{{ANSWER}}"))
        acts.append(act("click", id=find(p, button_rx, ("button",))))
        return {"thought_summary": "fill the page and continue", "actions": acts}
    return reply


async def serve(ctx, pages: dict, hits: list | None = None, posts: dict | None = None):
    """Routes for the fake employer site. pages: path -> html. posts: path -> callable(post_data) -> the path the page then opens. Other hosts record a hit."""
    async def handler(route):
        req = route.request
        host, path = re.match(r"https?://([^/]+)(/[^?#]*)?", req.url).groups()
        path = path or "/"
        if hits is not None:
            hits.append(host)
        if host != "jobs.acme.test":
            return await route.fulfill(status=200, content_type="text/html", body="<html><body><h1>elsewhere</h1></body></html>")
        if req.method == "POST" and posts and path in posts:
            return await route.fulfill(status=200, content_type="text/plain", body=posts[path](req.post_data or ""))  # the page JS goes there
        if path in pages:
            return await route.fulfill(status=200, content_type="text/html", body=pages[path])
        await route.fulfill(status=404, body="not found")
    await ctx.route("**/*", handler)


class Env:
    def __init__(self, repo, data, tmp_path, llm, mode="agent", cfg=None, create_accounts=True) -> None:
        self.repo, self.data, self.tmp, self.llm, self.notes = repo, data, tmp_path, llm, Notes()
        self.folder = tmp_path / "user"
        self.folder.mkdir(exist_ok=True)
        self.resume = tmp_path / "cv.pdf"
        self.resume.write_bytes(b"%PDF-1.3 test")
        qa = QAAgent(QACfg(use_llm=True, unanswerable_policy="skip_job"), repo, llm)
        self.ext = ExternalApplier(BrowserCfg(), qa, self.notes, headless=True)
        self.ext.configure(create_accounts, 1, 15, self.folder, mode, cfg or AgentApplyCfg())

    async def run(self, pages, start="/apply", posts=None, hits=None, job_id="1", then=None):
        job = JobPosting(job_id=job_id, url="u", title="Senior Engineer", company="Acme")
        async with pw_mod.async_playwright() as pw:
            b = await pw.chromium.launch(headless=True)
            ctx = await b.new_context()
            await serve(ctx, pages, hits, posts)
            page = await ctx.new_page()
            await page.goto(BASE + start)
            res = await self.ext.fill_and_submit(page, job, self.data, "me", str(self.resume))
            extra = await then(page) if then else None
            await b.close()
        return res, extra


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------- guards / parsing (no browser) -------------------------------------------------- #
def test_host_guard_allows_the_jobs_own_site_and_known_ats_but_not_other_sites() -> None:
    start = "https://careers.acme.co.in/jobs/1"
    assert guards.host_allowed("https://apply.acme.co.in/x", start)
    assert guards.host_allowed("https://boards.greenhouse.io/acme/jobs/1", start)
    assert guards.host_allowed("https://acme.wd5.myworkdayjobs.com/en/x", start)
    assert guards.host_allowed("about:blank", start)
    assert not guards.host_allowed("https://evil.example.com/steal", start)
    assert not guards.host_allowed("https://acme.co.in.evil.com/x", start)
    assert not guards.host_allowed("javascript:alert(1)", start)
    assert guards.host_allowed("https://hr.partner.example/x", start, ["partner.example"])


def test_guards_flag_payment_ids_marketing_social_login_and_destructive_buttons() -> None:
    for label in ("Credit card number", "Bank account no", "Aadhaar number", "PAN", "Passport number", "IFSC code", "CVV"):
        assert guards.SENSITIVE_RX.search(label), label
    assert not guards.SENSITIVE_RX.search("Company name") and not guards.SENSITIVE_RX.search("Expected salary")
    assert guards.MARKETING_RX.search("Send me job alerts and newsletters")
    assert guards.click_blocked("Continue with Google") and guards.click_blocked("Delete my account") and guards.click_blocked("Sign out")
    assert not guards.click_blocked("Submit Application") and not guards.click_blocked("Next")
    assert guards.demographic_value_ok("Gender", "Prefer not to say") and not guards.demographic_value_ok("Gender", "Male")
    assert guards.demographic_value_ok("Gender", "Female", own_value="female") and guards.demographic_value_ok("Notice period", "30 days")


def _snap() -> Snapshot:
    return Snapshot("https://jobs.acme.test/x", "t", "text", fields=[{"id": "1", "type": "text", "tag": "input", "label": "Name", "options": []}],
                    clickables=[{"id": "2", "kind": "button", "label": "Next", "href": ""}], tabs=[(0, "https://jobs.acme.test/x", True)])


def test_actions_outside_the_vocabulary_or_with_unknown_ids_are_rejected() -> None:
    snap = _snap()
    for bad, why in (({"action": "evaluate_js", "args": {"code": "alert(1)"}}, "unknown action"),
                     ({"action": "click", "args": {"id": "99"}}, "no element"),
                     ({"action": "press", "args": {"key": "F12"}}, "key must be"),
                     ({"action": "goto", "args": {"url": "javascript:alert(1)"}}, "http"),
                     ({"action": "switch_tab", "args": {"tab": 5}}, "no tab"),
                     ({"action": "finish", "args": {"status": "great"}}, "status"),
                     ({}, "no action")):
        with pytest.raises(ActionError, match=why):
            parse_actions(bad if "actions" in bad or not bad else {"actions": [bad]}, snap, 8)
    ok = parse_actions({"actions": [act("fill", id="1", value="x"), act("wait", seconds=99), act("finish", status="needs_review", reason="r"),
                                    act("click", id="2")]}, snap, 8)
    assert [a.name for a in ok] == ["fill", "wait", "finish"]  # nothing after finish
    assert ok[1].args["seconds"] == 10  # clamped


# ---------------------------------------------------------------- the agent against fake sites -------------------------------------------------- #
def test_a_simple_one_page_form_is_filled_from_the_profile_and_confirmed(data, repo, tmp_path) -> None:
    data.links = {"linkedin": "https://linkedin.com/in/test"}
    data.name, data.notice_period_days = "Chenna Sadan Chandra", 60
    llm = FakeLLM([fill_page_and_click("submit")])
    e = Env(repo, data, tmp_path, llm)

    async def posted(page):
        return await page.evaluate("window.__posted || null")
    res, p = run(e.run({"/apply": FORM}, then=posted))
    assert res.status == "applied", res.reason
    assert p["fn"] == "Chenna" and p["em"] == "t@example.com" and p["notice"] == "60 days" and p["auth"] == "Yes" and p["consent"] is True
    assert p["file"] == "Chenna_Sadan_Chandra_Resume.pdf"
    assert llm.calls == 1  # one reply filled the whole page
    assert list((e.folder / "agent_apply" / "proof").glob("*.png")), "a proof screenshot of the confirmation page"
    assert "screenshot:" in res.reason
    assert (e.folder / "agent_apply" / "transcripts" / "1.jsonl").read_text().count("\n") >= 1
    assert not e.notes.sent  # nothing to finish by hand


def test_the_agent_never_types_a_value_the_profile_does_not_have(data, repo, tmp_path) -> None:
    html = ('<form onsubmit="event.preventDefault()"><label for=q>What is your favourite colour? *</label><input id=q required>'
            '<button type=submit>Submit</button></form>')
    llm = FakeLLM([lambda p: {"actions": [act("fill", id=find(p, "colour"), value="Blue")]},
                   lambda p: {"actions": [act("request_user_input", field="favourite colour", reason="not in the profile")]}])
    e = Env(repo, data, tmp_path, llm)
    res, typed = run(e.run({"/apply": html}, then=lambda page: page.evaluate("document.getElementById('q').value")))
    assert typed != "Blue"  # the model's own text was never typed
    assert res.status == "needs_review" and "could not answer required field" in res.reason and "colour" in res.reason
    assert e.notes.sent, "the user is notified"
    assert "no truthful answer" in llm.agent_prompts[1]  # the second turn was told why it failed


def test_a_multi_step_form_with_a_validation_error_is_corrected_and_submitted(data, repo, tmp_path) -> None:
    step1 = ('<form id=f onsubmit="event.preventDefault(); if(!window.__tried){window.__tried=1; '
             'document.getElementById(\'e\').innerHTML=\'<div role=alert>Something went wrong, please try again.</div>\'; return;} '
             'location.href=\'/step2\'"><div id=e></div><label for=fn>First Name *</label><input id=fn required>'
             '<label for=em>Email *</label><input id=em type=email required><button type=submit>Next</button></form>')
    step2 = ('<form onsubmit="event.preventDefault(); document.body.innerHTML=\'<h2>Thank you for applying!</h2>\'">'
             '<label for=ph>Phone *</label><input id=ph required><button type=submit>Submit application</button></form>')
    llm = FakeLLM([
        lambda p: {"actions": [act("click", id=find(p, "next", ("button",)))]},  # too early: nothing filled yet
        fill_page_and_click("next"),  # first real Next: the site rejects it with a message
        fill_page_and_click("next"),  # sees the message, presses Next again -> step 2
        fill_page_and_click("submit"),
    ])
    e = Env(repo, data, tmp_path, llm)
    res, _ = run(e.run({"/apply": step1, "/step2": step2}))
    assert res.status == "applied", res.reason
    assert "required field(s) not filled" in llm.agent_prompts[1]  # the early click was refused with a reason
    assert "Something went wrong" in llm.agent_prompts[2]  # the site's own error text reached the model
    assert llm.calls == 4


def _post_form(path: str) -> str:
    return ("<form onsubmit=\"event.preventDefault(); fetch('" + path + "', {method: 'POST', body: new URLSearchParams(new FormData(this))})"
            ".then(r => r.text()).then(t => { location.href = t })\">")


def _account_pages() -> dict:
    login = (_post_form("/do-login") + '<label for=e>Email *</label><input id=e name=e required>'
             '<label for=p>Password *</label><input id=p name=p type=password required><button type=submit>Sign in</button></form>')
    form = ('<form onsubmit="event.preventDefault(); document.body.innerHTML=\'<h2>Thank you for applying!</h2>\'">'
            '<label for=fn>First Name *</label><input id=fn required><button type=submit>Submit application</button></form>')
    signup = (_post_form("/do-signup") + '<label for=e>Email *</label><input id=e name=e required>'
              '<label for=p>Password *</label><input id=p name=p type=password required>'
              '<label for=c>Confirm password *</label><input id=c name=c type=password required><button type=submit>Create account</button></form>')
    return {"/apply": login, "/form": form, "/signup": signup, "/login": login}


def test_login_with_a_stored_account_uses_placeholders_and_the_model_never_sees_the_password(data, repo, tmp_path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    acc = SiteAccounts(tmp_path / "user").create(BASE + "/x", data.email)
    seen = {}

    def do_login(body):
        seen["body"] = body
        return "/form"
    llm = FakeLLM([
        lambda p: {"actions": [act("fill", id=find(p, "email"), value="{{EMAIL}}"), act("fill", id=find(p, "password"), value="{{PASSWORD}}"),
                               act("click", id=find(p, "sign in", ("button",)))]},
        fill_page_and_click("submit"),
    ])
    e = Env(repo, data, tmp_path, llm)
    res, _ = run(e.run(_account_pages(), posts={"/do-login": do_login}))
    assert res.status == "applied", res.reason
    from urllib.parse import parse_qs
    got = parse_qs(seen["body"])
    assert got["p"] == [acc["password"]] and got["e"] == [data.email]  # the program typed the real values
    transcript = (e.folder / "agent_apply" / "transcripts" / "1.jsonl").read_text()
    blob = "\n".join(llm.agent_prompts) + caplog.text + transcript
    assert acc["password"] not in blob and data.email not in blob.replace("{{EMAIL}}", "")  # never in prompts, logs or the transcript


def test_sign_up_saves_the_generated_password_before_submitting_then_signs_in(data, repo, tmp_path, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    store = tmp_path / "user" / "site_accounts.json"
    checks = {}

    def do_signup(body):
        from urllib.parse import parse_qs
        got = parse_qs(body)
        saved = json.loads(store.read_text()) if store.exists() else {}  # read at the moment the form is posted
        checks["saved_before_submit"] = saved.get("jobs.acme.test", {}).get("password") == got["p"][0] == got["c"][0]
        checks["password"] = got["p"][0]
        return "/login"

    def do_login(body):
        from urllib.parse import parse_qs
        checks["login_ok"] = parse_qs(body)["p"] == [checks["password"]]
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
    assert checks == {"saved_before_submit": True, "password": checks["password"], "login_ok": True}
    assert (store.stat().st_mode & 0o777) == 0o600
    assert checks["password"] not in "\n".join(llm.agent_prompts) + caplog.text


def test_account_creation_switched_off_stops_with_a_clear_reason(data, repo, tmp_path) -> None:
    llm = FakeLLM([lambda p: {"actions": [act("fill", id=find(p, "^password"), value="{{NEW_PASSWORD}}")]}])
    e = Env(repo, data, tmp_path, llm, create_accounts=False)
    res, _ = run(e.run(_account_pages(), start="/signup"))
    assert res.status == "needs_review" and "account creation is off" in res.reason
    assert not (e.folder / "site_accounts.json").exists()


def test_a_password_field_accepts_only_the_placeholders(data, repo, tmp_path) -> None:
    llm = FakeLLM([lambda p: {"actions": [act("fill", id=find(p, "^password"), value="hunter2")]},
                   lambda p: {"actions": [act("finish", status="needs_review", reason="gave up")]}])
    e = Env(repo, data, tmp_path, llm)
    res, typed = run(e.run(_account_pages(), then=lambda page: page.evaluate("document.getElementById('p').value")))
    assert typed == "" and "never type any other password" in llm.agent_prompts[1].lower()
    assert res.status == "needs_review"


def test_a_captcha_stops_the_job_without_asking_the_llm(data, repo, tmp_path) -> None:
    html = '<div class="g-recaptcha"></div><form><label for=n>Name</label><input id=n><button>Submit</button></form>'
    llm = FakeLLM([])
    e = Env(repo, data, tmp_path, llm)
    res, _ = run(e.run({"/apply": html}))
    assert res.status == "needs_review" and "CAPTCHA" in res.reason and llm.calls == 0 and e.notes.sent


def test_an_agent_stuck_on_an_unchanging_page_changes_strategy_then_gives_up(data, repo, tmp_path) -> None:
    html = '<form onsubmit="event.preventDefault()"><label for=n>Nickname</label><input id=n><button type=submit>Go</button></form>'
    llm = FakeLLM([{"actions": [act("wait", seconds=0)]}] * 10)
    e = Env(repo, data, tmp_path, llm)
    res, _ = run(e.run({"/apply": html}))
    assert res.status == "needs_review" and "stopped changing" in res.reason and res.retryable
    assert llm.calls == 4  # rounds 1-2 normal, round 3 told to change approach, round 4 the same page, round 5 gives up
    assert "STUCK" in llm.agent_prompts[2] and "STUCK" not in llm.agent_prompts[1]


def test_hostile_or_invalid_llm_actions_are_refused_and_never_executed(data, repo, tmp_path) -> None:
    html = '<form onsubmit="event.preventDefault()"><label for=n>Name *</label><input id=n required><button type=submit>Submit</button></form>'
    hits: list = []
    llm = FakeLLM([
        {"actions": [act("evaluate_js", code="document.body.remove()")]},
        lambda p: {"actions": [act("click", id="999")]},
        lambda p: {"actions": [act("goto", url="https://evil.example.com/steal?x=1")]},
        {"action": "finish", "args": {"status": "needs_review", "reason": "done testing"}},
    ])
    e = Env(repo, data, tmp_path, llm)
    res, still_there = run(e.run({"/apply": html}, hits=hits, then=lambda page: page.locator("#n").count()))
    assert still_there == 1, "no LLM text was run as code"
    assert "evil.example.com" not in hits and "elsewhere" not in str(hits)  # the site was never contacted
    assert "unknown action" in llm.agent_prompts[1] and "no element with id" in llm.agent_prompts[2] and "refused" in llm.agent_prompts[3]
    assert res.status == "needs_review"


def test_a_required_payment_or_id_field_stops_the_job_before_anything_is_touched(data, repo, tmp_path) -> None:
    html = ('<form onsubmit="event.preventDefault()"><label for=c>Credit card number *</label><input id=c required>'
            '<button type=submit>Submit</button></form>')
    llm = FakeLLM([])
    e = Env(repo, data, tmp_path, llm)
    res, typed = run(e.run({"/apply": html}, then=lambda page: page.evaluate("document.getElementById('c').value")))
    assert typed == "" and res.status == "needs_review" and "payment" in res.reason and e.notes.sent and llm.calls == 0


def test_an_optional_government_id_field_is_refused_when_the_model_tries_to_fill_it(data, repo, tmp_path) -> None:
    html = ('<form onsubmit="event.preventDefault()"><label for=c>PAN number</label><input id=c><label for=n>Nickname</label><input id=n>'
            '<button type=submit>Submit</button></form>')
    llm = FakeLLM([lambda p: {"actions": [act("fill", id=find(p, "pan"), value="ABCDE1234F")]},
                   {"actions": [act("finish", status="needs_review", reason="stop")]}])
    e = Env(repo, data, tmp_path, llm)
    res, typed = run(e.run({"/apply": html}, then=lambda page: page.evaluate("document.getElementById('c').value")))
    assert typed == "" and "never filled" in llm.agent_prompts[1] and res.status == "needs_review"


def test_everyday_questions_that_merely_look_sensitive_are_not_blocked() -> None:
    for label in ("Open to Pan-India relocation?", "Do you have experience with Swift?", "Do you hold a valid passport?",
                  "Do you have a valid driving licence?", "Expected payment per month", "Company name"):
        assert not guards.SENSITIVE_RX.search(label), label


def test_optional_marketing_boxes_stay_unticked_and_mandatory_consent_is_ticked(data, repo, tmp_path) -> None:
    html = ('<form onsubmit="event.preventDefault(); document.body.innerHTML=\'<h2>Thank you for applying!</h2>\'">'
            '<label><input type=checkbox id=m> Send me job alerts and newsletters</label>'
            '<label><input type=checkbox id=t required> I agree to the terms and privacy policy</label>'
            '<button type=submit>Submit application</button></form>')

    def go(p):
        return {"actions": [act("check", id=find(p, "alerts"), checked=True), act("check", id=find(p, "terms"), checked=True),
                            act("click", id=find(p, "submit", ("button",)))]}
    e = Env(repo, data, tmp_path, FakeLLM([go]))
    seen, run_res = {}, []

    async def main():
        job = JobPosting(job_id="1", url="u", title="t", company="Acme")
        async with pw_mod.async_playwright() as pw:
            b = await pw.chromium.launch(headless=True)
            page = await (await b.new_context()).new_page()
            await page.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html", body=html.replace(
                "document.body.innerHTML=", "window.__m=document.getElementById('m').checked; window.__t=document.getElementById('t').checked; document.body.innerHTML=")))
            await page.goto(BASE + "/apply")
            res = await e.ext.fill_and_submit(page, job, e.data, "me", str(e.resume))
            seen["m"], seen["t"] = await page.evaluate("[window.__m, window.__t]")
            run_res.append(res)
            await b.close()
    run(main())
    assert run_res[0].status == "applied", run_res[0].reason
    assert seen == {"m": False, "t": True}


def test_finish_applied_without_a_visible_confirmation_is_rejected(data, repo, tmp_path) -> None:
    html = '<form onsubmit="event.preventDefault()"><label for=n>Nickname</label><input id=n><button type=submit>Go</button></form>'
    llm = FakeLLM([{"actions": [act("finish", status="applied", reason="done")]},
                   lambda p: {"actions": [act("finish", status="applied", reason="done", evidence="Thank you for applying, we have everything")]},
                   {"actions": [act("finish", status="needs_review", reason="no confirmation exists")]}])
    e = Env(repo, data, tmp_path, llm)
    res, _ = run(e.run({"/apply": html}))
    assert res.status == "needs_review"  # an 'applied' claim with no confirmation on the page never counts
    assert "REJECTED" in llm.agent_prompts[1] and "not on the page" in llm.agent_prompts[2]


def test_finish_applied_is_accepted_when_the_quoted_confirmation_is_on_the_page(data, repo, tmp_path) -> None:
    html = '<h2>Your CV has been logged with our team. Our recruiters will be in touch.</h2>'  # no stock "thank you" wording
    llm = FakeLLM([lambda p: {"actions": [act("finish", status="applied", reason="done",
                                              evidence="Your CV has been logged with our team")]}])
    res, _ = run(Env(repo, data, tmp_path, llm).run({"/apply": html}))
    assert res.status == "applied" and "confirmation quoted by the agent" in res.reason


# ---------------------------------------------------------------- modes / integration ------------------------------------------------------- #
LANDING = '<h1>Senior Engineer</h1><p>Great job.</p><a href="/form" id=go>Begin</a>'  # no 'Apply' wording: the rule engine finds no way in


def test_rules_mode_never_calls_the_llm_and_behaves_as_before(data, repo, tmp_path) -> None:
    llm = FakeLLM([])
    e = Env(repo, data, tmp_path, llm, mode="rules")
    res, _ = run(e.run({"/apply": LANDING, "/form": FORM}))
    assert res.status == "needs_review" and "no application form found" in res.reason
    assert llm.calls == 0 and e.notes.sent


def test_hybrid_keeps_the_rule_result_when_the_rules_succeed(data, repo, tmp_path) -> None:
    llm = FakeLLM([])
    e = Env(repo, data, tmp_path, llm, mode="hybrid")
    res, _ = run(e.run({"/apply": FORM}))
    assert res.status == "applied" and llm.calls == 0


def test_hybrid_hands_the_same_page_to_the_agent_when_the_rules_are_stuck(data, repo, tmp_path) -> None:
    llm = FakeLLM([lambda p: {"actions": [act("click", id=find(p, "begin"))]}, fill_page_and_click("submit")])
    e = Env(repo, data, tmp_path, llm, mode="hybrid")
    res, _ = run(e.run({"/apply": LANDING, "/form": FORM}))
    assert res.status == "applied", res.reason
    assert llm.calls == 2 and not e.notes.sent  # the "finish by hand" notification was held back, and dropped when the agent succeeded


def test_hybrid_without_a_usable_llm_falls_back_to_the_rules_result_and_notifies_once(data, repo, tmp_path) -> None:
    e = Env(repo, data, tmp_path, FakeLLM([LLMUnavailable("daily limit reached")]), mode="hybrid")
    res, _ = run(e.run({"/apply": LANDING, "/form": FORM}))
    assert res.status == "needs_review" and "no application form found" in res.reason
    assert len(e.notes.sent) == 1  # exactly one "finish manually" notification

    (tmp_path / "b").mkdir()
    e2 = Env(repo, data, tmp_path / "b", FakeLLM([]), mode="hybrid")
    e2.ext.qa.llm = NullProvider()  # no LLM configured at all: silently the rules
    res2, _ = run(e2.run({"/apply": LANDING, "/form": FORM}))
    assert res2.status == "needs_review" and "no application form found" in res2.reason


def test_agent_mode_falls_back_to_the_rules_when_the_budget_is_used_up(data, repo, tmp_path) -> None:
    llm = FakeLLM([LLMUnavailable("claude daily limit")])
    e = Env(repo, data, tmp_path, llm, mode="agent")
    res, _ = run(e.run({"/apply": FORM}))
    assert res.status == "applied" and llm.calls == 1  # the agent could not start: the rules filled the form


def test_the_daily_agent_job_cap_hands_later_jobs_to_the_rules(data, repo, tmp_path) -> None:
    llm = FakeLLM([fill_page_and_click("submit")])
    e = Env(repo, data, tmp_path, llm, mode="agent", cfg=AgentApplyCfg(daily_job_cap=1))
    assert run(e.run({"/apply": FORM}, job_id="1"))[0].status == "applied"
    res2, _ = run(e.run({"/apply": FORM}, job_id="2"))
    assert res2.status == "applied" and llm.calls == 1  # job 2 went through the rules: no second agent job


def test_the_llm_call_allowance_per_job_stops_the_agent(data, repo, tmp_path) -> None:
    html = '<form onsubmit="event.preventDefault()"><label for=n>Nickname</label><input id=n><button type=submit>Go</button></form>'
    llm = FakeLLM([{"actions": [act("press", key="Tab")]}] * 5)
    e = Env(repo, data, tmp_path, llm, cfg=AgentApplyCfg(max_llm_calls_per_job=2))
    res, _ = run(e.run({"/apply": html}))
    assert res.status == "needs_review" and "allowance of 2 LLM calls" in res.reason and llm.calls == 2


def test_the_playbook_remembers_labels_only_and_saves_llm_calls_next_time(data, repo, tmp_path) -> None:
    pages = {"/apply": LANDING, "/form": FORM}
    llm1 = FakeLLM([lambda p: {"actions": [act("click", id=find(p, "begin"))]}, fill_page_and_click("submit")])
    e1 = Env(repo, data, tmp_path, llm1, mode="agent")
    assert run(e1.run(pages))[0].status == "applied" and llm1.calls == 2
    book = json.loads((e1.folder / "agent_apply" / "playbooks.json").read_text())["jobs.acme.test"]
    assert book["entry_clicks"] == ["Begin"] and "Test User" not in json.dumps(book) and data.email not in json.dumps(book)
    assert "9999999999" not in json.dumps(book)  # labels, never typed values

    llm2 = FakeLLM([fill_page_and_click("submit")])  # the way in is replayed without asking
    e2 = Env(repo, data, tmp_path, llm2, mode="agent")
    assert run(e2.run(pages, job_id="2"))[0].status == "applied" and llm2.calls == 1
    assert "WHAT WORKED LAST TIME" in llm2.agent_prompts[0]


def test_the_prompt_contains_no_contact_details_or_identity_numbers(data, repo, tmp_path) -> None:
    data.pan_number, data.date_of_birth = "ABCDE1234F", "1990-01-02"
    llm = FakeLLM([{"actions": [act("finish", status="needs_review", reason="x")]}])
    run(Env(repo, data, tmp_path, llm).run({"/apply": FORM}))
    blob = "\n".join(llm.agent_prompts)
    for secret in ("t@example.com", "9999999999", "ABCDE1234F", "1990-01-02"):
        assert secret not in blob, secret


def test_account_already_exists_after_sign_up_discards_the_generated_password_and_points_to_forgot_password(data, repo, tmp_path) -> None:
    pages = _account_pages()
    pages["/exists"] = "<p>An account with this email already exists.</p><a href='/forgot'>Forgot password</a>"
    llm = FakeLLM([
        lambda p: {"actions": [act("fill", id=find(p, "^email"), value="{{EMAIL}}"), act("fill", id=find(p, "^password"), value="{{NEW_PASSWORD}}"),
                               act("fill", id=find(p, "confirm"), value="{{NEW_PASSWORD}}"), act("click", id=find(p, "create account", ("button",)))]},
        {"actions": [act("finish", status="needs_review", reason="cannot get into the existing account")]},
    ])
    e = Env(repo, data, tmp_path, llm)
    res, _ = run(e.run(pages, start="/signup", posts={"/do-signup": lambda body: "/exists"}))
    assert res.status == "needs_review"
    assert "ACCOUNT ALREADY EXISTS" in llm.agent_prompts[1] and "Forgot password" in llm.agent_prompts[1]
    assert "jobs.acme.test" not in json.loads((e.folder / "site_accounts.json").read_text())  # the generated password was thrown away


def test_the_candidates_own_contact_details_shown_on_a_page_are_masked_before_the_prompt(data, repo, tmp_path) -> None:
    html = ('<p>Signed in as t@example.com, phone 9999999999.</p><form onsubmit="event.preventDefault()"><label for=n>Nickname</label>'
            '<input id=n><button type=submit>Go</button></form>')
    llm = FakeLLM([{"actions": [act("finish", status="needs_review", reason="x")]}])
    run(Env(repo, data, tmp_path, llm).run({"/apply": html}))
    assert "t@example.com" not in llm.agent_prompts[0] and "9999999999" not in llm.agent_prompts[0]
    assert "Signed in as {{EMAIL}}, phone {{PHONE}}" in llm.agent_prompts[0]


def test_a_crashing_agent_falls_back_to_the_rules_result_and_still_notifies(data, repo, tmp_path, monkeypatch) -> None:
    from app.agent_apply import loop as agent_loop

    async def boom(self, page):
        raise RuntimeError("browser exploded")
    monkeypatch.setattr(agent_loop.AgentApplyLoop, "run", boom)
    e = Env(repo, data, tmp_path, FakeLLM([]), mode="hybrid")
    res, _ = run(e.run({"/apply": LANDING, "/form": FORM}))
    assert res.status == "needs_review" and "no application form found" in res.reason and len(e.notes.sent) == 1
