"""A tiny fake of linkedin.com and an employer site, served through Playwright request interception (no network).

The default markup follows what the real, logged-in site was observed to serve (Dec 2026): result cards identified by
componentkey="job-card-component-ref-<id>" with a "Dismiss <title> job" button, a right-hand detail pane (title link, "Company, X" link,
"About the job"), and an external Apply control that is a link to /safety/go/?url=<employer url>. The Easy Apply button and modal could not be
observed (no Easy Apply job was in the captured pages), so their markup here is a best guess. Older markup is available with layout="legacy".
Tests prove OUR logic; only a headed run proves the real site still looks like this.
"""
from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, quote, urlparse

HOST_LI, HOST_ACME = "www.linkedin.com", "careers.acme.example"

JOBS = {
    "1001": dict(title="Python Developer", company="Acme", loc="Bengaluru, India", posted="2 hours ago", kind="easy", extra=[]),
    "1002": dict(title="Senior Python Engineer", company="Globex", loc="Bengaluru, India", posted="5 hours ago", kind="external", extra=[]),
    "1003": dict(title="Python Developer II", company="Initech", loc="Bengaluru, India", posted="1 day ago", kind="interstitial", extra=[]),
    "1004": dict(title="Backend Python Developer", company="Hooli", loc="Bengaluru, India", posted="1 day ago", kind="applied", extra=[]),
    "1005": dict(title="Pastry Chef", company="Bakery", loc="Bengaluru, India", posted="3 hours ago", kind="easy", extra=[], desc="Bake bread and cakes."),
    "1006": dict(title="Python Developer - Cloud", company="Umbrella", loc="Bengaluru, India", posted="4 hours ago", kind="easy", extra=["pilot"]),
    "1008": dict(title="Python Engineer - Data", company="Stark", loc="Bengaluru, India", posted="7 hours ago", kind="external", extra=["cover"]),
    "1007": dict(title="Python Engineer - Platform", company="Wayne", loc="Bengaluru, India", posted="6 hours ago", kind="external", extra=["essay"]),
}
DESC = "We use Python, FastAPI, AWS and Docker every day to build services. " * 8
NAV = "<nav class='global-nav'><a href='/feed/'>Home</a></nav>"


def _empl(i: str) -> str:
    return f"https://{HOST_ACME}/jobs/{i}/apply"


# ------------------------------------------------------------------------------------------------ results
def results_html(ids: list[str], layout: str = "current") -> str:
    if layout == "legacy":
        cards = ""
        for i in ids:
            j = JOBS[i]
            cards += (f"<li data-occludable-job-id='{i}'><a class='job-card-list__title' href='/jobs/view/{i}/?trk=x'>{j['title']}</a>"
                      f"<div class='job-card-container__primary-description'>{j['company']}</div>"
                      f"<ul><li class='job-card-container__metadata-item'>{j['loc']}</li></ul><time>{j['posted']}</time>"
                      f"{'<span>Easy Apply</span>' if j['kind'] == 'easy' else ''}</li>")
        return f"<html><body>{NAV}<div class='jobs-search-results-list' style='height:200px;overflow:auto'><ul>{cards}</ul></div></body></html>"
    cards = ""
    for n, i in enumerate(ids):
        j = JOBS[i]
        sel = f"<p>Selected, {j['title']} (Verified job) {j['title']}</p>" if n == 0 else ""
        cards += (f"<div componentkey='job-card-component-ref-{i}'><div componentkey='job-card-component-ref-{i}'><div>{sel}"
                  f"<span>{j['title']} (Verified job)</span><span>{j['title']}</span><p>{j['company']}</p><p>{j['loc']}</p>"
                  f"<button aria-label='Dismiss {j['title']} job'></button></div>"
                  f"<div><p>2 connections work here</p><span>Posted {j['posted']}</span><span>{j['posted']}</span><p>·</p><p>Be an early applicant</p></div></div></div>")
    return (f"<html><body><header><a href='/mynetwork/'>Network</a></header><div role='search'>Describe the job you want</div>"
            f"<p>99+ results</p>{cards}</body></html>")


# ------------------------------------------------------------------------------------------------ Easy Apply modal (guessed markup)
def _radio(q: str, name: str) -> str:
    return (f"<fieldset><legend>{q}</legend><label><input type=radio name={name} value=Yes required> Yes</label>"
            f"<label><input type=radio name={name} value=No> No</label></fieldset>")


def modal_for(i: str) -> str:
    j = JOBS[i]
    questions = [("number", "How many years of work experience do you have with Python?"), ("radio", "Are you legally authorized to work in India?")]
    if "pilot" in j["extra"]:
        questions.append(("radio", "Do you hold a valid pilot license?"))
    q_html = "".join(
        (f"<label for=q{n}>{q}</label><input id=q{n} type=number required>" if t == "number" else _radio(q, f"r{n}")) for n, (t, q) in enumerate(questions))
    steps = json.dumps([
        "<h3>Contact info</h3><label for=em>Email address</label><select id=em required><option>Select an option</option><option>t@example.com</option></select>"
        "<label for=ph>Mobile phone number</label><input id=ph required value='9999999999'>",
        "<h3>Resume</h3><div class='jobs-document-upload-redesign-card__container--selected'>my_resume.pdf (selected)</div>",
        f"<h3>Additional questions</h3>{q_html}",
    ])
    return """
<div id=host></div>
<script>
const STEPS = %s; let step = 0; window.__discarded = false; window.__sent = false;
function openModal() {
  host.innerHTML = `<div class="jobs-easy-apply-modal" role="dialog"><button aria-label="Dismiss" onclick="dismiss()">x</button>
    <div id=body></div><div id=err></div><input type=checkbox id=follow-company-checkbox checked><label for=follow-company-checkbox>Follow Acme</label>
    <div id=nav></div></div>`; render();
}
function render() {
  body.innerHTML = STEPS[step] || '';
  const last = step === STEPS.length;
  if (last) body.innerHTML = '<h3>Review your application</h3><p>Looks good</p>';
  nav.innerHTML = step < STEPS.length - 1 ? '<button aria-label="Continue to next step" onclick="go()">Next</button>'
     : step === STEPS.length - 1 ? '<button aria-label="Review your application" onclick="go()">Review</button>'
     : '<button aria-label="Submit application" onclick="submit()">Submit application</button>';
}
function go() {
  const bad = [...body.querySelectorAll('input[required],select[required]')].filter(e => e.type === 'radio'
      ? !body.querySelector('input[name="'+e.name+'"]:checked') : (!e.value || e.value.startsWith('Select')));
  err.innerHTML = bad.length ? '<div class="artdeco-inline-feedback--error">Please enter a valid answer</div>' : '';
  if (!bad.length) { step++; render(); }
}
function submit() {
  window.__follow = !!(document.getElementById('follow-company-checkbox') && document.getElementById('follow-company-checkbox').checked);
  window.__sent = true; host.innerHTML = '<div class="jobs-easy-apply-modal" role="dialog"><h3>Application sent</h3><p>Your application was sent to company</p>'
    + '<button aria-label="Dismiss" onclick="host.innerHTML=\\'\\'">Done</button></div>';
}
function dismiss() {
  host.innerHTML += '<div role="dialog" id=confirm><button data-control-name="discard_application_confirm_btn" onclick="window.__discarded=true;host.innerHTML=\\'\\'">Discard</button></div>';
}
</script>""" % steps


# ------------------------------------------------------------------------------------------------ job detail
def _apply_control(i: str, layout: str) -> str:
    j = JOBS[i]
    if j["kind"] == "applied":
        return "<button class='jobs-apply-button' aria-label='Applied'><span>Applied</span></button>"
    if j["kind"] == "easy":
        if layout == "legacy":
            return f"<button class='jobs-apply-button' aria-label='Easy Apply to {j['title']} at {j['company']}' onclick='openModal()'>Easy Apply</button>"
        return f"<button aria-label='Easy Apply to {j['title']} at {j['company']}' onclick='openModal()'><span>Easy Apply</span></button>"
    safety = f"/safety/go/?url={quote(_empl(i), safe='')}"
    if j["kind"] == "interstitial":  # the button variant: opens the "leaving LinkedIn" page in a new tab
        return f"<button aria-label='Apply on company website' onclick=\"window.open('{safety}')\"><span>Apply</span></button>"
    if layout == "legacy":
        return (f"<a class='jobs-apply-button' aria-label='Apply to {j['title']} on company website' href='#' "
                f"onclick=\"window.open('{_empl(i)}');return false\">Apply</a>")
    # what the real page serves: a link whose href already carries the employer URL
    return f"<a aria-label='Apply on company website' href='https://{HOST_LI}{safety}' target='_blank'><span>Apply</span></a>"


def detail_html(i: str, layout: str = "current") -> str:
    j = JOBS[i]
    if layout == "legacy":
        return (f"<html><body>{NAV}<h1 class='t-24'>{j['title']}</h1>"
                f"<div class='job-details-jobs-unified-top-card__company-name'><a href='/company/x'>{j['company']}</a></div>"
                f"<div class='job-details-jobs-unified-top-card__primary-description-container'>{j['loc']} · {j['posted']} · 10 applicants</div>"
                f"<div class='job-details-fit-level-preferences'><button>Hybrid</button><button>Full-time</button></div>"
                f"<div id='job-details'>{j.get('desc', DESC)}</div>{_apply_control(i, 'legacy')}{modal_for(i)}</body></html>")
    return (f"<html><body><header><a href='/mynetwork/'>Network</a></header>"
            f"<main><div><a aria-label='Company, {j['company']}.' href='/company/x/life/'>{j['company']}</a>"
            f"<p><a href='https://{HOST_LI}/jobs/view/{i}/?trackingId=abc'>{j['title']}</a></p><p>{j['loc']}</p><span>·</span><span>{j['posted']}</span><span>·</span>"
            f"<span>Over 100 people clicked apply</span><span>Hybrid</span><span>Full-time</span>"
            f"{_apply_control(i, 'current')}<button aria-label='Save the job'><span>Save</span></button></div>"
            f"<div><h2>About the job</h2><div>{j.get('desc', DESC)}</div></div></main>{modal_for(i)}</body></html>")


def employer_html(i: str) -> str:
    extra = ""
    if "essay" in JOBS[i]["extra"]:
        extra = "<label for=es>Describe your experience flying aircraft *</label><textarea id=es required></textarea>"
    if "cover" in JOBS[i]["extra"]:
        extra += "<label for=cl>Cover letter *</label><input id=cl type=file required>"
    return f"""<html><body><h1>{JOBS[i]['title']} - apply</h1><div id=app>
<form onsubmit="event.preventDefault(); window.__posted={{n:nm.value,e:em.value,p:ph.value}}; document.getElementById('app').innerHTML='<h2>Thank you for applying!</h2>';">
<label for=nm>Full name *</label><input id=nm required><label for=em>Email *</label><input id=em type=email required>
<label for=ph>Phone</label><input id=ph><label for=cv>Resume *</label><input id=cv type=file required>{extra}
<button type=submit>Submit Application</button></form></div></body></html>"""


GEO = {"bengaluru": ("105214831", "Bengaluru, Karnataka, India"), "hyderabad": ("105556991", "Hyderabad, Telangana, India"),
       "pune": ("110308773", "Pune City, Maharashtra, India"), "mumbai": ("106164952", "Mumbai, Maharashtra, India")}


class LinkedInMock:
    def __init__(self, password: str = "pw", logged_in: bool = False, login_style: str = "new", feed_style: str = "classic", layout: str = "current") -> None:
        # login_style: "new" = the markup linkedin.com serves today (random ids, type=email, <span> labels, SSO buttons first); "legacy" = the old ids
        # feed_style: "classic" nav class, "hashed" (only links, no recognisable classes), "bare" (nothing recognisable at all)
        # layout: "current" = result cards / detail pane as observed in Dec 2026; "legacy" = the older class-based markup
        self.saved_headline = ""
        self.password, self.logged_in, self.login_style, self.feed_style, self.layout = password, logged_in, login_style, feed_style, layout
        self.sso_clicked = False
        self.requests: list[str] = []
        self.geo_lookups: list[str] = []
        self.last_search: dict = {}
        self.geo_fail = False
        self.events: list[str] = []  # in order: "list" (a results page), "detail" (a job opened inside a search), "employer" (a company site)

    async def handler(self, route) -> None:
        url = route.request.url
        u = urlparse(url)
        self.requests.append(u.netloc + u.path)

        async def ok(body: str, status: int = 200, ctype: str = "text/html") -> None:
            await route.fulfill(status=status, content_type=ctype, body=body, headers={"set-cookie": "li_at=mock; Path=/"} if self.logged_in else {})

        if u.netloc == HOST_ACME:
            m = re.match(r"/jobs/(\d+)/apply", u.path)
            self.events.append("employer")
            return await ok(employer_html(m[1]) if m else "<h1>Acme careers</h1>")
        if u.netloc != HOST_LI:
            return await route.abort()
        p = u.path
        if p.startswith("/feed"):
            nav = {"classic": NAV, "hashed": "<header><a href='/feed/'>Home</a><a href='/mynetwork/'>My Network</a><a href='/jobs/'>Jobs</a></header>", "bare": ""}[self.feed_style]
            return await ok(f"<html><body>{nav}<h1>Feed</h1></body></html>" if self.logged_in
                            else "<html><body><h1>Welcome to LinkedIn</h1><a href='/signup/cold-join'>Join now</a></body></html>")
        if p.startswith("/in/me") or p == "/profile-save":
            if p == "/profile-save":
                self.saved_headline = route.request.post_data or ""
                self.events.append("profile-save")
                return await ok("ok")
            return await ok("""<html><body><h1>Me</h1><button aria-label="Edit intro" onclick="d.showModal()">pencil</button>
              <button aria-label="Edit profile photo">photo</button>
              <dialog id=d><h2>Edit intro</h2><label for=h>Headline*</label><input id=h type=text value="Java Developer at Acme">
              <button onclick="fetch('/profile-save',{method:'POST',body:h.value}).then(()=>d.close())">Save</button></dialog>
              <script>const d=document.getElementById('d'),h=document.getElementById('h')</script></body></html>""")
        if p == "/sso-clicked":
            self.sso_clicked = True
            return await ok("sso")
        if p == "/login" and self.login_style == "new":
            return await ok("""<html><body>
              <button type="button" onclick="fetch('/sso-clicked')"><span>Sign in with Microsoft</span></button>
              <button type="button" onclick="fetch('/sso-clicked')"><span>Sign in with Apple</span></button>
              <input id="_R_ejrrrh79_" type="email" autocomplete="username webauthn">
              <input id="_R_1lrrrh79_" type="password" autocomplete="current-password">
              <button type="button" aria-label="Show password"></button><a href="/passwordReset/">Forgot password?</a>
              <button type="button" onclick="go()"><span>Sign in</span></button>
              <script>function go() { const u = document.querySelector('input[type=email]').value, pw = document.querySelector('input[type=password]').value;
                fetch('/login-submit',{method:'POST',body:u+'|'+pw}).then(r=>r.text()).then(t=>{
                  if(t==='ok') location='/feed/'; else if(t==='challenge') location='/checkpoint/challenge/';
                  else document.body.insertAdjacentHTML('beforeend','<div role="alert" id=error-for-password>'+t+'</div>')})}</script></body></html>""")
        if p == "/login":
            return await ok("""<html><body><form onsubmit="event.preventDefault(); fetch('/login-submit',{method:'POST',body:u.value+'|'+pw.value}).then(r=>r.text()).then(t=>{
              if(t==='ok') location='/feed/'; else if(t==='challenge') location='/checkpoint/challenge/'; else document.body.insertAdjacentHTML('beforeend','<div id=error-for-password>'+t+'</div>')})">
              <input id=username><input id=password type=password name=pw><button type=submit>Sign in</button></form>
              <script>const u=document.getElementById('username'),pw=document.getElementById('password');</script></body></html>""")
        if p == "/login-submit":
            pwd = (route.request.post_data or "").split("|")[-1]
            self.logged_in = pwd == self.password
            return await ok("ok" if pwd == self.password else "challenge" if pwd == "challenge" else "That's not the right password")
        if p.startswith("/checkpoint"):
            return await ok("<html><body><h1>Let's do a quick security check</h1><input name='pin'></body></html>")
        if p.startswith("/jobs-guest/api/typeaheadHits"):
            q = (parse_qs(u.query).get("query") or [""])[0]
            self.geo_lookups.append(q)
            if self.geo_fail:
                return await ok("<html>rate limited</html>")
            gid, name = GEO.get(q.strip().lower(), ("", ""))
            return await ok(json.dumps([{"id": gid, "type": "GEO", "displayName": name}] if gid else []), ctype="application/json")
        if p.startswith("/jobs/search/") or p.startswith("/jobs/search-results"):
            q = parse_qs(u.query)
            if "currentJobId" in q:
                if "keywords" not in q:  # the bare form: LinkedIn shows the Jobs home banner, no job pane
                    return await ok("<html><body><header><a href='/mynetwork/'>Network</a></header><h2>Search for more than just job titles</h2>"
                                    "<p><a href='/jobs/view/999/'>Search for more than just job titles</a></p></body></html>")
                self.events.append("detail")
                return await ok(detail_html(q["currentJobId"][0], self.layout))  # a job selected inside a search: the pane
            self.last_search = q
            self.events.append("list")
            ids = list(JOBS)
            start = int((q.get("start") or ["0"])[0])
            return await ok(results_html(ids if start == 0 else [], self.layout))
        if m := re.match(r"/jobs/view/(\d+)", p):
            return await ok(detail_html(m[1], self.layout))
        if p.startswith("/safety/go"):
            dest = parse_qs(u.query).get("url", [""])[0]
            return await ok(f"<html><body><h1>You are about to leave LinkedIn</h1><button onclick=\"location='{dest}'\">Continue</button></body></html>")
        return await ok("<html><body>?</body></html>", 404)
