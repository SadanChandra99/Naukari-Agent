"""Company-site form filler, exercised in real Chromium against mock employer pages (no network)."""
from __future__ import annotations

import asyncio

import pytest

from app.ai.qa_agent import QAAgent
from app.config import BrowserCfg, QACfg
from app.jobs import JobPosting
from app.naukri.external_apply import ExternalApplier

pw_mod = pytest.importorskip("playwright.async_api")

FORM = """
<html><body><div id="app">
<h1>Senior Engineer</h1>
<form id="f" onsubmit="event.preventDefault();
  if(!document.querySelector('#fn').value){return;}
  window.__posted={fn:fn.value,ln:ln.value,em:em.value,ph:ph.value,li:li.value,notice:notice.value,
     auth:(document.querySelector('input[name=auth]:checked')||{}).value, consent:consent.checked,
     file:(resume.files[0]||{}).name};
  document.getElementById('app').innerHTML='<h2>Thank you for applying!</h2>';">
  <label for="fn">First Name *</label><input id="fn" required>
  <label for="ln">Last Name *</label><input id="ln" required>
  <label for="em">Email *</label><input id="em" type="email" required>
  <label for="ph">Phone</label><input id="ph" type="tel">
  <label for="li">LinkedIn Profile</label><input id="li">
  <label for="resume">Resume/CV *</label><input id="resume" type="file" required>
  <label for="notice">What is your notice period?</label>
  <select id="notice" required><option value="">Select...</option><option>Immediate</option><option>30 days</option>
     <option>60 days</option><option>90 days</option></select>
  <fieldset><legend>Are you legally authorized to work in India? *</legend>
    <label><input type="radio" name="auth" value="Yes" required> Yes</label>
    <label><input type="radio" name="auth" value="No"> No</label></fieldset>
  <label><input type="checkbox" id="consent" required> I agree to the privacy policy</label>
  <button type="submit">Submit Application</button>
</form></div></body></html>
"""


class _N:
    async def notify(self, *a, **k):
        return None


def _applier(repo):
    qa = QAAgent(QACfg(use_llm=False, unanswerable_policy="use_default"), repo, None)
    return ExternalApplier(BrowserCfg(), qa, _N(), headless=True)


async def _run(html, data, repo, tmp_path, check=None):
    resume = tmp_path / "cv.pdf"
    resume.write_bytes(b"%PDF-1.3 test")
    job = JobPosting(job_id="1", url="u", title="Senior Engineer", company="Acme")
    async with pw_mod.async_playwright() as pw:
        b = await pw.chromium.launch(headless=True)
        page = await b.new_page()
        await page.set_content(html)
        res = await _applier(repo).fill_and_submit(page, job, data, "me", str(resume))
        posted = await page.evaluate("window.__posted || null")
        await b.close()
    return res, posted


def test_fills_and_submits_a_typical_employer_form(data, repo, tmp_path):
    data.links = {"linkedin": "https://linkedin.com/in/test"}
    data.name = "Chenna Sadan Chandra"
    data.notice_period_days = 60
    res, posted = asyncio.run(_run(FORM, data, repo, tmp_path))
    assert res.status == "applied", res.reason
    assert posted == {"fn": "Chenna", "ln": "Chandra", "em": "t@example.com", "ph": "9999999999",
                      "li": "https://linkedin.com/in/test", "notice": "60 days", "auth": "Yes", "consent": True,
                      "file": "Chenna_Sadan_Chandra_Resume.pdf"}  # professional file name, not 'cv.pdf'


def test_stops_for_login_wall(data, repo, tmp_path):
    html = "<form><label for=e>Email</label><input id=e><label for=p>Password</label><input id=p type=password><button>Sign in</button></form>"
    res, posted = asyncio.run(_run(html, data, repo, tmp_path))
    assert res.status == "needs_review" and "account" in res.reason and posted is None


def test_unanswerable_required_question_gets_the_default_answer_and_continues(data, repo, tmp_path):
    html = ('<form onsubmit="event.preventDefault();window.__posted=1"><label for=q>Describe your biggest weakness *</label>'
            '<textarea id=q required></textarea><button type=submit>Submit</button></form>')
    res, posted = asyncio.run(_run(html, data, repo, tmp_path))  # no LLM -> default answer, form is still submitted
    assert posted == 1


def test_never_claims_applied_without_a_confirmation(data, repo, tmp_path):
    html = ('<form onsubmit="event.preventDefault()"><label for=n>First Name</label><input id=n>'
            '<button type=submit>Submit</button></form>')
    res, _ = asyncio.run(_run(html, data, repo, tmp_path))
    assert res.status == "needs_review"


def test_custom_radios_get_their_answer_text_and_the_question_from_the_aria_label():
    """LinkedIn Easy Apply (Dec 2026): <input type=radio aria-label="<question>"> + an empty <label for> + the answer text ("Yes") in a sibling <p>."""
    from playwright.sync_api import sync_playwright
    from app.naukri.external_apply import EXTRACT_JS
    html = """<dialog open><div><div><input type=radio id=a name=g aria-label="Are you willing to relocate to Hyderabad?"><label for=a></label></div><p>Yes</p></div>
              <div><div><input type=radio id=b name=g aria-label="Are you willing to relocate to Hyderabad?"><label for=b></label></div><p>No</p></div></dialog>"""
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.set_content(html)
        out = pg.evaluate(EXTRACT_JS)
        b.close()
    assert len(out) == 1 and out[0]["label"] == "Are you willing to relocate to Hyderabad?"
    assert [o["label"] for o in out[0]["options"]] == ["Yes", "No"]


def test_a_taught_entry_click_is_replayed_on_that_site(repo, tmp_path):
    import asyncio
    from playwright.async_api import async_playwright
    from app.teach.recorder import save_playbook
    save_playbook(tmp_path, "careers.acme.test", ["Begin my application"])
    ap = _applier(repo)
    ap.configure(False, 1, 5, tmp_path)

    async def go():
        async with async_playwright() as p:
            b = await p.chromium.launch()
            pg = await b.new_page()
            await pg.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html",
                           body="<button onclick=\"document.body.insertAdjacentHTML('beforeend','<input id=x>')\">Begin my application</button>"))
            await pg.goto("http://careers.acme.test/job/1")
            done = await ap._replay_taught_entry(pg)
            shown = await pg.locator("#x").count()
            await pg.goto("http://other.test/job/1")
            other = await ap._replay_taught_entry(pg)  # a site nobody taught: nothing is clicked
            await b.close()
            return done, shown, other
    assert asyncio.run(go()) == (True, 1, False)


def test_autofill_with_resume_picks_the_users_file_in_the_chooser_without_finder(repo, tmp_path):
    import asyncio
    from playwright.async_api import async_playwright
    from app.teach.recorder import save_playbook
    resume = tmp_path / "me_resume.pdf"
    resume.write_bytes(b"%PDF-1.3 mine")
    save_playbook(tmp_path, "careers.acme.test", ["Autofill with Resume"])
    ap = _applier(repo)
    ap.configure(False, 1, 5, tmp_path)
    ap._resume_for_chooser = str(resume)

    async def go():
        async with async_playwright() as p:
            b = await p.chromium.launch()
            pg = await b.new_page()
            await pg.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html", body="""<button onclick="i.click()">Autofill with Resume</button>
                <input id=i type=file style="display:none" onchange="document.title=this.files[0].name">"""))
            await pg.goto("http://careers.acme.test/job/1")
            ok = await ap._replay_taught_entry(pg)
            await pg.wait_for_timeout(300)
            title = await pg.title()
            await b.close()
            return ok, title
    assert asyncio.run(go()) == (True, "me_resume.pdf")


def test_apply_entry_is_found_by_its_text_even_when_the_accessible_name_has_the_job_title(repo):
    import asyncio
    from playwright.async_api import async_playwright
    ap = _applier(repo)
    pages = {
        "/job": """<a href="/linkedin">Apply using LinkedIn</a><a aria-label="Apply Now Software Engineer" href="/apply?id=1">Apply Now</a><a href="/x">Apply Now Other Job</a>""",
        "/pos": """<a href="/save">Save job</a><a href="/p/apply">Apply To Position</a>""",
        "/btn": """<button onclick="document.body.innerHTML='<input id=f>'">I'm interested</button>""",
        "/none": """<a href="/search">View jobs &amp; apply</a><a href="/alert">Create alert</a>""",
        "/apply": "<input id=f>", "/p/apply": "<input id=f>"}

    async def go():
        out = {}
        async with async_playwright() as p:
            b = await p.chromium.launch()
            pg = await b.new_page()
            await pg.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html", body=pages.get(r.request.url.split("acme.test")[-1].split("?")[0], "<p>x</p>")))
            for path in ("/job", "/pos", "/btn", "/none"):
                await pg.goto("http://careers.acme.test" + path)
                out[path] = (await ap._click_apply_entry(pg), pg.url.split("acme.test")[-1], await pg.locator("#f").count())
            await b.close()
        return out
    out = asyncio.run(go())
    assert out["/job"][:2] == (True, "/apply?id=1") and out["/pos"][:2] == (True, "/p/apply")  # the page's own Apply, never "using LinkedIn" / another job
    assert out["/btn"] == (True, "/btn", 1) and out["/none"][0] is False


def test_custom_hidden_radios_are_ticked_through_their_label_or_wrapper(repo):
    import asyncio
    from playwright.async_api import async_playwright
    from app.naukri.external_apply import EXTRACT_JS
    html = """<div><div><input type=radio id=a name=g aria-label="Are you at least 18 years of age or older?" style="position:absolute;opacity:0;width:0;height:0">
              <label for=a style="display:inline-block;width:16px;height:16px;border:1px solid"></label></div><p>Yes</p></div>
              <div><div><input type=radio id=b name=g aria-label="Are you at least 18 years of age or older?" style="position:absolute;opacity:0;width:0;height:0">
              <label for=b style="display:inline-block;width:16px;height:16px;border:1px solid"></label></div><p>No</p></div>"""
    ap = _applier(repo)

    async def go():
        async with async_playwright() as p:
            b = await p.chromium.launch()
            pg = await b.new_page()
            await pg.set_content(html)
            f = (await pg.evaluate(EXTRACT_JS))[0]
            await ap._apply_answer(pg, pg.locator(f'[data-ag="{f["id"]}"]').first, f, "radio", "Yes")
            res = (await pg.locator("#a").is_checked(), await pg.locator("#b").is_checked())
            await b.close()
            return res
    assert asyncio.run(go()) == (True, False)
