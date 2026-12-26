# LinkedIn module

Applies to jobs on LinkedIn for every user who switches it on: **LinkedIn Easy Apply**, and **"Apply" jobs that open the employer's own
website / ATS** (Workday, Greenhouse, Lever, Ashby, SmartRecruiters, iCIMS, Taleo, SuccessFactors, ... or a custom career page), which are
filled in from the user's profile data and CV. It never edits the LinkedIn profile.

> **Risk, in plain words.** Automating LinkedIn can break its Terms of Service and may get an account restricted. The module keeps the
> volume low, paces itself like a person, stops at any security check and never touches your LinkedIn profile, but it cannot remove that
> risk. Use it at your own risk. The same note is shown in the UI before the LinkedIn login is entered.

## Set up (per user)
1. **Edit user -> LinkedIn**: tick *Apply on LinkedIn too* and enter the LinkedIn email + password (stored in the user's private
   `.env` as `LINKEDIN_EMAIL` / `LINKEDIN_PASSWORD`, `chmod 600`, never returned by the API or logged, never sent to the AI).
2. **Preferences -> LinkedIn**: job titles / cities (empty = the user's own titles and cities), work modes, seniority, whether to use Easy Apply
   and/or company sites, caps (default **15 per day, 5 per run**), *Create accounts on company sites when needed* (**off** by default) and
   *Never apply on these sites*.
3. Run it from the **LinkedIn tab of the Dashboard** (Start / Stop per user, Start all), or **Run -> LinkedIn**, or **Naukri + LinkedIn** to run both sites
   at the same time (see "Running Naukri and LinkedIn side by side" in docs/UI.md), or put it on the repeat schedule (*What to repeat*). Users with LinkedIn
   switched on get `both` automatically when you use *Save and start* in the user form.
4. The first login: if LinkedIn shows a security check (CAPTCHA, PIN, "verify it's you", 2-step), the run **pauses** and tells you. Use headed
   mode (`HEADLESS=false`), finish the check in the browser window, and the session is saved (`data/sessions/<user>/linkedin_state.json`, separate
   from Naukri's). Cloud/headless runs cannot do this: seed the state file from a local headed login.

## What it does, step by step
- **Search**: your titles x cities, newest first (`f_TPR` 24h / week / month ladder, `sortBy=DD`), work-mode and seniority filters (seniority is derived from
  the CV's years of experience unless you chose), 2 result pages per title. IDs are stored as `li:<number>` so they never collide with Naukri.
- **Evaluate**: each new job's page is opened for the description and the apply type, then scored by the same matcher as Naukri (skills, title, location,
  company lists, exclude words, freshness). Jobs already applied to, or whose apply path you switched off, are skipped with the reason.
- **Easy Apply**: the modal is read step by step; every question is answered from your data (profile -> saved answers -> AI, **never a guess**); the resume
  already on your LinkedIn account is reused (otherwise your CV is uploaded under a professional name); *Follow company* is unticked. "Applied" is
  recorded only when LinkedIn shows its confirmation. If anything required cannot be answered, the draft is **discarded** and the question goes to your inbox.
- **Company sites**: LinkedIn's *Apply* opens the employer's site (the "leaving LinkedIn" page is passed through), the ATS is detected, small per-vendor
  steps run (Workday "Apply manually", Greenhouse iframe, Lever apply page, SmartRecruiters "I'm interested"), then the generic form engine fills every page.
  It counts as applied only on a real confirmation page/text. CAPTCHA, email verification and account walls stop it and need you (*Finish manually*).
  A required cover-letter **file** is only filled with your own `cover_letter.*` in the user's folder, never with the resume.

## "Needs your input"
The agent never guesses salary, legal, personal or technical facts. A question your data cannot answer creates one inbox item per job + question
(**Needs your input** in the menu; the Dashboard card shows a count). Answer it, optionally *always answer this exact question this way* (saved
as a custom answer in the profile), and the job goes back to the queue. *Skip this job* drops it. Missing profile facts (CTC, notice period, work
authorisation for a country, languages) are asked the same way, once.

Facts you can add to a profile to answer more questions automatically: `authorized_countries`, `requires_sponsorship`, `languages`, `expected_salary`
(per currency, e.g. `{USD: 90000}`; INR comes from `expected_ctc_lpa` and is never converted), `security_clearance`, `links.linkedin`.

## Safety, enforced in code
- **Read-only on your LinkedIn profile.** Every click on linkedin.com goes through `app/linkedin/guard.py`, which refuses anything that edits the profile,
  messages/connects/follows/endorses/posts/reacts, opens settings or Premium. A test fails if any module clicks without the guard.
- Human-like pacing (20-60 s between applications), per-user caps, and a **separate circuit breaker** for LinkedIn: HTTP 999/429/403 or "unusual activity"
  pauses LinkedIn for hours without pausing Naukri. LinkedIn's own "Easy Apply limit reached" stops applying for the rest of the day.
- A LinkedIn problem in a combined run never fails the Naukri half.
- Always live: there is no dry-run mode and no approval step.

## Selectors drift: how to fix them without code
LinkedIn changes its markup often and these selectors were written without access to the live site. If a step stops working (login form not
found, no cards, Easy Apply button not found, modal buttons), copy `config/selectors.linkedin.override.yaml.example` to
`config/selectors.linkedin.override.yaml` and add the new selector under the key named in `app/linkedin/selectors.py`; overrides are tried first.
Run once headed (`make live` or Run page with the browser visible) and watch where it stops (`data/debug`, the run log).

## When a step stops working: snapshots
If the login form, the job cards, the Apply button or the Easy Apply form cannot be found, the module saves a screenshot and the page's HTML to
`data/debug/linkedin-<step>-<time>.(png|html)` and puts the path in the error. Open them, find the element, and add its selector to
`config/selectors.linkedin.override.yaml`. They stay on this computer and may show your name: look before sharing one.

## How a run works (and why it applies within minutes)
A run takes `li_titles_per_run` (default **4**) of the user's titles, rotating through the rest on later runs, and for each title and city it: searches (page 2 only if
page 1 was full) -> reads each new job -> scores it -> **applies to what qualified right away** -> moves to the next search. It stops at the per-run cap (default 5). Titles
that are really listing text (`Walk-in || Face To Face Interview | ...`, ads, dates) are ignored for both LinkedIn and Naukri searches.
For each application the result keeps a **screenshot of the confirmation page** and the confirmation sentence (`data/proof/<user>/`), so "applied" can be checked.
Company sites that need an account are only completed when *Create accounts on company sites when needed* is on; otherwise they are left under *Finish manually*
with the reason. A site that refuses automated visitors ("Access Denied") is reported as such: apply on it by hand.

## How to tell it is really working
- **Dashboard -> LinkedIn tab**: the card shows what the agent found (*waiting to apply / skipped / to finish by hand / failed*), the last run's result and, for a
  failure, the reason. *Applied today* only counts applications LinkedIn confirmed.
- **Results -> LinkedIn**: every job it looked at, with the reason it was skipped, queued, applied or left for you. **Needs your input** lists questions it would
  not guess. In LinkedIn itself, *My Jobs -> Applied* shows what was really submitted.
- **Live activity** (Dashboard) streams each step; `data/logs/agent.log` has the full record; snapshots of unexpected pages are in `data/debug/`.
- A run that says *running* with 0 applied is normal for the first minutes: it searches every title x city, opens each new job to read it, scores it, and only then applies.

## What is verified, and what is not
**Checked against pages the app saved from the real linkedin.com (Dec 2026):** the login page, the search results (25 cards on each of 102 pages) and the job detail pane (title,
company, location, description, and the "Apply on company website" link that carries the employer URL). Searches are pinned to the user's city with LinkedIn's own place id, because the
current interface ignores a bare `location=` and falls back to the account's default country. **Not seen on the real site: the Easy Apply button and form** (no Easy Apply job was on
the captured pages), so that part is still a best guess; the first Easy Apply attempts save snapshots of the real form to `data/debug/linkedin-easy-step*`.
**Earlier check of the login page (logged out, nothing submitted):** LinkedIn had rebuilt it (random element ids,
`type=email` + `autocomplete="username webauthn"`, `type=button` with the label in a `<span>`, "Sign in with Microsoft/Apple" before "Sign in"); the selectors
now find the email box, the password box and the real "Sign in" button, and a logged-out `/feed/` is recognised as signed out. **Everything after
login (job search, cards, Easy Apply, the signed-in navigation) has not been seen on the real site.**

Verified by automated tests (real Chromium, a local fake of linkedin.com and of an employer site, no network): URL building, card/detail parsing,
login / reuse / wrong password / security check, the click guard, search -> queue, Easy Apply (all field types, validation, discard on unknown
questions, never following the company), the external hand-off incl. the interstitial, ATS detection, the inbox lifecycle, caps, breakers,
the API and the UI. **Not verified: the real linkedin.com and real ATS sites.** Expect to tune selectors on the first headed run.

## Optional: refresh the LinkedIn profile (`li_update_profile`)
Off by default (LinkedIn stays read-only). When a user turns it on, each LinkedIn run first re-saves the user's own headline with a trailing "."
added or removed, at most every `profile_update.refresh_every_minutes` (30). Only "Edit intro" and "Save" can be clicked (`guard.li_edit_click`);
nothing else on the profile is touched and "notify network" is never switched on. Set `li_update_profile: true` in the user's `overrides.yaml`.
The real edit dialog has not been seen yet: if it fails, a snapshot is saved to `data/debug/linkedin-profile-*`.

## Teach mode (show the agent how to fill a company application)
Results -> "Finish manually" (or a failed LinkedIn job) -> **Teach**. A visible browser opens the company page. Fill it in as you normally would and
click **Done teaching**. The agent saves (1) every question you answered and your answer as your own `custom_answers` (they win on every site that asks
the same question) and (2) the buttons you pressed before the form appeared (e.g. "Apply now") as a per-site playbook in `site_playbook.json` in your
folder, replayed next time that site comes up. Passwords, codes, card/government ids and CAPTCHAs are never recorded. Needs `browser.headless: false`.
