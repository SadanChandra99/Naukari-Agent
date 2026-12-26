"""Company-site applier: accounts, multi-step forms, widgets, retries (real Chromium, mock employer pages, no network)."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.ai.qa_agent import QAAgent
from app.config import BrowserCfg, QACfg
from app.jobs import JobPosting
from app.naukri.external_apply import ExternalApplier, ExternalResult
from app.naukri.site_accounts import SiteAccounts

pw_mod = pytest.importorskip("playwright.async_api")

APPLICATION = """
function application() {
  app.innerHTML = `<form id=a onsubmit="event.preventDefault();
      window.__posted={name:nm.value, email:em.value, ph:ph.value}; app.innerHTML='<h2>Thank you for applying!</h2>';">
    <label for=nm>Full name *</label><input id=nm required>
    <label for=em>Email *</label><input id=em type=email required>
    <label for=ph>Phone</label><input id=ph>
    <label for=cv>Resume *</label><input id=cv type=file required>
    <button type=submit>Submit Application</button></form>`;
}
"""

SIGNUP = """<div id=app></div><script>""" + APPLICATION + """
function signup() {
  app.innerHTML = `<h1>Create your account</h1><form onsubmit="event.preventDefault();
      window.__acct={email:e.value,p1:p1.value,p2:p2.value};
      VERIFY ? (app.innerHTML='<p>Please verify your email. We have sent you a link.</p>') : application();">
    <label for=e>Email *</label><input id=e type=email required>
    <label for=p1>Password *</label><input id=p1 type=password required>
    <label for=p2>Confirm password *</label><input id=p2 type=password required>
    <button type=submit>Create account</button></form>`;
}
signup();
</script>"""

LOGIN = """<div id=app></div><script>""" + APPLICATION + """
app.innerHTML = `<h1>Sign in</h1><form onsubmit="event.preventDefault(); window.__login={u:u.value,p:p.value}; application();">
    <label for=u>Email or username</label><input id=u>
    <label for=p>Password</label><input id=p type=password>
    <button type=submit>Sign in</button></form>`;
</script>"""


class _N:
    async def notify(self, *a, **k):
        return None


def applier(repo, folder: Path | None, create=True, steps=15):
    ap = ExternalApplier(BrowserCfg(), QAAgent(QACfg(use_llm=False, unanswerable_policy="use_default"), repo, None), _N(), headless=True)
    ap.configure(create, 2, steps, folder)
    return ap


async def run(html, data, repo, tmp_path, folder=None, create=True, steps=15, ap=None):
    resume = tmp_path / "cv.pdf"
    resume.write_bytes(b"%PDF-1.3 test")
    job = JobPosting(job_id="1", url="u", title="Engineer", company="Acme")
    async with pw_mod.async_playwright() as pw:
        b = await pw.chromium.launch(headless=True)
        page = await b.new_page()
        await page.set_content(html)
        res = await (ap or applier(repo, folder, create, steps)).fill_and_submit(page, job, data, "me", str(resume))
        out = {k: await page.evaluate(f"window.{k} || null") for k in ("__posted", "__acct", "__login")}
        await b.close()
    return res, out


def test_creates_an_account_then_applies(data, repo, tmp_path):
    res, out = asyncio.run(run(SIGNUP.replace("VERIFY", "false"), data, repo, tmp_path, folder=tmp_path))
    assert res.status == "applied", res.reason
    acct = out["__acct"]
    assert acct["email"] == data.email and acct["p1"] == acct["p2"] and len(acct["p1"]) >= 12
    saved = json.loads((tmp_path / "site_accounts.json").read_text())
    assert saved[""]["password"] == acct["p1"]  # stored for next time
    assert oct((tmp_path / "site_accounts.json").stat().st_mode)[-3:] == "600"
    assert out["__posted"]["name"] == "Test User" and out["__posted"]["email"] == data.email


def test_signs_in_with_the_stored_account(data, repo, tmp_path):
    SiteAccounts(tmp_path).create("about:blank", data.email)
    stored = json.loads((tmp_path / "site_accounts.json").read_text())[""]["password"]
    res, out = asyncio.run(run(LOGIN, data, repo, tmp_path, folder=tmp_path))
    assert res.status == "applied", res.reason
    assert out["__login"] == {"u": data.email, "p": stored}


def test_stops_for_email_verification_but_keeps_the_account(data, repo, tmp_path):
    res, out = asyncio.run(run(SIGNUP.replace("VERIFY", "true"), data, repo, tmp_path, folder=tmp_path))
    assert res.status == "needs_review" and "verified" in res.reason and not res.retryable
    assert (tmp_path / "site_accounts.json").exists()


def test_no_account_is_created_when_switched_off(data, repo, tmp_path):
    res, _ = asyncio.run(run(SIGNUP.replace("VERIFY", "false"), data, repo, tmp_path, folder=tmp_path, create=False))
    assert res.status == "needs_review" and "account" in res.reason
    assert not (tmp_path / "site_accounts.json").exists()


ADDRESS_FORM = """<div id=app><form onsubmit="event.preventDefault();
   window.__posted={addr:addr.value, city:city.value, state:state.value, pin:pin.value, year:year.value, start:start.value,
     country:country.value, auth:(document.querySelector('input[name=auth]:checked')||{}).value, spons:(document.querySelector('input[name=sp]:checked')||{}).value,
     gender:gender.value, skill:skill.value};
   app.innerHTML='<h2>Application submitted successfully</h2>';">
 <label for=addr>Current address *</label><input id=addr required>
 <label for=city>City *</label><input id=city required>
 <label for=state>State *</label><input id=state required>
 <label for=pin>Pin code *</label><input id=pin required>
 <label for=country>Country *</label><input id=country required>
 <label for=year>Year of passing *</label><input id=year required>
 <label for=start>Earliest start date *</label><input id=start type=date required>
 <label for=gender>Gender</label><select id=gender><option value="">Select</option><option>Male</option><option>Female</option><option>Prefer not to say</option></select>
 <fieldset><legend>Are you legally authorized to work in India? *</legend><label><input type=radio name=auth value=Yes required> Yes</label><label><input type=radio name=auth value=No> No</label></fieldset>
 <fieldset><legend>Will you now or in the future require visa sponsorship? *</legend><label><input type=radio name=sp value=Yes required> Yes</label><label><input type=radio name=sp value=No> No</label></fieldset>
 <label for=skill>Primary skill *</label><input id=skill role=combobox aria-autocomplete=list required>
 <button type=submit>Submit</button></form></div>"""


def test_fills_address_dates_dropdowns_and_screening_defaults(data, repo, tmp_path):
    data.location, data.education[0].year = "Hyderabad", 2019
    res, out = asyncio.run(run(ADDRESS_FORM, data, repo, tmp_path))
    assert res.status == "applied", res.reason
    p = out["__posted"]
    assert (p["city"], p["state"], p["pin"], p["country"]) == ("Hyderabad", "Telangana", "500081", "India")
    assert p["addr"] == "Hyderabad, Telangana, 500081" and p["year"] == "2019"
    assert p["auth"] == "Yes" and p["spons"] == "No" and p["gender"] == "Prefer not to say"
    assert len(p["start"]) == 10 and p["start"][4] == "-"  # ISO date accepted by <input type=date>
    assert p["skill"]  # a combobox field is never left empty


MULTISTEP = """<div id=app></div><script>
let step = 0;
const pages = [
 `<label for=a>Phone</label><input id=a><button type=button onclick="go()">Next</button>`,
 `<label for=b>Notice period</label><input id=b><button type=button onclick="go()">Continue</button>`,
 `<label for=c>Expected CTC (LPA)</label><input id=c><button type=button onclick="go()">Submit Application</button>`];
function go(){ step++; if (step >= pages.length) { app.innerHTML='<h2>Thank you for applying</h2>'; } else render(); }
function render(){ app.innerHTML = pages[step]; }
render();
</script>"""


def test_follows_a_multi_step_form_to_the_confirmation(data, repo, tmp_path):
    res, _ = asyncio.run(run(MULTISTEP, data, repo, tmp_path))
    assert res.status == "applied" and "3 step" in res.reason


def test_gives_up_when_the_form_never_accepts(data, repo, tmp_path):
    html = """<div id=app><form onsubmit="event.preventDefault(); x.setAttribute('aria-invalid','true')">
      <label for=x>Referral code *</label><input id=x required><button type=submit>Submit</button></form></div>"""
    res, _ = asyncio.run(run(html, data, repo, tmp_path))
    assert res.status == "needs_review" and "keeps rejecting" in res.reason and res.retryable


def test_required_date_of_birth_is_never_invented(data, repo, tmp_path):
    html = """<form><label for=d>Date of birth *</label><input id=d required><button type=submit>Submit</button></form>"""
    res, _ = asyncio.run(run(html, data, repo, tmp_path))
    assert res.status == "needs_review" and "profile" in res.reason


def test_retries_a_flaky_attempt_then_succeeds(data, repo, tmp_path):
    ap = applier(repo, None)
    calls = []

    async def fake(page, job, d, profile, resume):
        calls.append(1)
        return ExternalResult("needs_review", "flaky", "", True) if len(calls) == 1 else ExternalResult("applied", "ok", "")
    ap.fill_and_submit = fake  # type: ignore[method-assign]

    async def go():
        async with pw_mod.async_playwright() as pw:
            b = await pw.chromium.launch(headless=True)
            page = await b.new_page()
            await page.set_content("<button id=b onclick=\"window.open('about:blank')\">Apply on company site</button>")
            r = await ap.apply_from_naukri(page, JobPosting(job_id="1", url="u"), data, "me", "", "#b")
            await b.close()
            return r
    res = asyncio.run(go())
    assert res.status == "applied" and len(calls) == 2


# ------------------------------------------------------------------------------------------------ real-world site shapes
LANDING_NEW_TAB = """<html><body><select aria-label="Display language"><option>English</option><option>Deutsch</option></select>
<h1>Software Engineer</h1><p>About the company and the job. We are hiring.</p>
<button onclick="window.open('https://jobs.acme.example/form')">Apply now</button></body></html>"""
FORM_PAGE = "<html><body><div id=app></div><script>" + APPLICATION + "application();</script></body></html>"


async def run_routed(data, repo, tmp_path, landing: str, extra_routes: dict[str, str] | None = None, ap=None):
    resume = tmp_path / "cv.pdf"
    resume.write_bytes(b"%PDF-1.3 test")
    job = JobPosting(job_id="1", url="u", title="Engineer", company="Acme")
    pages = {"https://jobs.acme.example/landing": landing, "https://jobs.acme.example/form": FORM_PAGE, **(extra_routes or {})}
    async with pw_mod.async_playwright() as pw:
        b = await pw.chromium.launch(headless=True)
        ctx = await b.new_context()

        async def handler(route):
            body = pages.get(route.request.url)
            await route.fulfill(status=200 if body else 404, content_type="text/html", body=body or "nope")
        await ctx.route("**/*", handler)
        page = await ctx.new_page()
        await page.goto("https://jobs.acme.example/landing")
        res = await (ap or applier(repo, None)).fill_and_submit(page, job, data, "me", str(resume))
        posted = None
        for p in ctx.pages:
            posted = posted or await p.evaluate("window.__posted || null")
        n_tabs = len(ctx.pages)
        await b.close()
    return res, posted, n_tabs


def test_a_landing_page_with_a_language_picker_and_an_apply_button_that_opens_a_new_tab(data, repo, tmp_path):
    """Rippling/Workable-style: the job description, a 'Display language' dropdown (not a form), and 'Apply now' that opens the form in a new tab."""
    res, posted, tabs = asyncio.run(run_routed(data, repo, tmp_path, LANDING_NEW_TAB))
    assert res.status == "applied", res.reason
    assert posted and posted["email"] == data.email  # the form in the NEW tab was the one that got filled and submitted


def test_an_apply_button_that_stays_on_the_same_tab_still_works(data, repo, tmp_path):
    landing = """<html><body><select aria-label="Display language"><option>English</option></select><h1>Job</h1>
      <button onclick="location='https://jobs.acme.example/form'">Apply now</button></body></html>"""
    res, posted, _ = asyncio.run(run_routed(data, repo, tmp_path, landing))
    assert res.status == "applied", res.reason
    assert posted is not None


def test_a_site_that_blocks_automated_visitors_is_reported_as_such(data, repo, tmp_path):
    blocked = "<html><head><title>Access Denied</title></head><body><h1>Access Denied</h1>You don't have permission to access this server.</body></html>"
    res, _, _ = asyncio.run(run_routed(data, repo, tmp_path, blocked))
    assert res.status == "needs_review" and "refused the automated visit" in res.reason and "by hand" in res.reason
    assert res.retryable is False  # retrying will not change a block


def test_a_normal_form_with_a_language_picker_is_still_filled_not_mistaken_for_a_landing_page(data, repo, tmp_path):
    page = """<html><body><select aria-label="Display language"><option>English</option></select><div id=app></div><script>""" + APPLICATION + """application();</script></body></html>"""
    res, posted, _ = asyncio.run(run_routed(data, repo, tmp_path, page))
    assert res.status == "applied" and posted["name"] == data.name
