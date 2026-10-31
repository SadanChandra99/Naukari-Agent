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
    qa = QAAgent(QACfg(use_llm=False), repo, None)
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


def test_stops_when_a_required_question_cannot_be_answered_truthfully(data, repo, tmp_path):
    html = ('<form onsubmit="event.preventDefault();window.__posted=1"><label for=q>Describe your biggest weakness *</label>'
            '<textarea id=q required></textarea><button type=submit>Submit</button></form>')
    res, posted = asyncio.run(_run(html, data, repo, tmp_path))  # no LLM -> unanswerable -> must not submit
    assert res.status == "needs_review" and "weakness" in res.reason and posted is None


def test_never_claims_applied_without_a_confirmation(data, repo, tmp_path):
    html = ('<form onsubmit="event.preventDefault()"><label for=n>First Name</label><input id=n>'
            '<button type=submit>Submit</button></form>')
    res, _ = asyncio.run(_run(html, data, repo, tmp_path))
    assert res.status == "needs_review"
