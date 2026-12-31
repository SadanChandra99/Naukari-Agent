# Web UI guide

## Run it
```bash
./start-backend.sh     # API + run manager on http://127.0.0.1:8742  (API docs: /api/docs)
./start-frontend.sh    # UI on http://localhost:5742
```
First run installs Python packages, Chromium and the UI packages, creates `.env` / `config/config.yaml` if missing and
generates the access token (`API_TOKEN` in `.env`). Docker: `docker compose up -d --build`, UI at http://localhost:8742.

## Screens
| Screen | What you do |
|---|---|
| **Dashboard** | One card per user: status, applied today / total / queued, Start applying, Applied jobs, Stop, Pause schedule, Edit. Live activity feed. Banner when something needs setting up (browser, Ollama, API key). |
| **Add / Edit user** | 1 upload a CV (auto-fills name, skills, titles) or type a name, 2 Naukri login (write-only), 3 preferences, 4 review + "allow to apply for real". |
| **Needs your input** | Questions the agent would not guess (LinkedIn applications, company sites). Answer once; the job goes back to the queue. |
| **Dashboard** | Two tabs, **Naukri** and **LinkedIn**. Each shows every user with that site's own status, numbers, Start / Stop and block timer. Buttons on top: **Start all** / **Stop all** for the tab, and **Run everyone on both sites**. |
| **Run** | Pick a site tab (**Naukri**, **LinkedIn** or **Naukri + LinkedIn**), tick users, choose the action, press Start. Runs always apply for real. Everything you start runs **in parallel**; each (user, site) has its own progress panel and Stop button. |
| **Results** | Applied / skipped / all jobs with filters and CSV export; "Answers given" lists every question the agent answered and from which source, with "make permanent". |

(Screenshots: add `docs/img/*.png` here.)

## Parameters you set per user
Current / expected CTC (LPA), notice period (0 = immediate), serving notice, willing to relocate, current city, preferred and search
locations (first = primary), job titles, experience range, minimum salary, minimum match score, words and companies to avoid, apply on
company sites, daily/per-run limits, allowed-to-apply-for-real. Facts a CV cannot hold (current / expected CTC, notice period) are never
guessed: if left empty, jobs whose questions ask for them are skipped (the Review step warns you). Titles, cities and the experience range
are pre-filled from the CV; the free-text "Anything else the agent should know" box and the preferred / avoided company lists steer job fit. They are saved in `config/profiles/<user>/profile_data.yaml` and `overrides.yaml` and apply to
the **next run** without a restart.

## "Apply on company site"
When a job says *Apply on company site* the agent opens the employer's form and completes it: name, contact, address / city / state /
pincode, passout year, CTC, notice period, work authorisation, links, resume upload and consent boxes, from the profile, then the LLM, then
defaults (nothing is left blank). It follows multi-step forms, re-fills validation errors and retries the whole application
(`external_max_attempts`, default 2). If the site needs an account it signs in with the stored one, or creates one with the user's email
and a generated password (`site_accounts.json` in the user's folder; switch off with "Create / use accounts on company sites").
It stops, and lists the job under **Results, Finish manually** with the link, for: CAPTCHA, email verification / OTP, a required date of
birth that is not in the profile, or a form that keeps rejecting the submission. An application only counts as applied after a
confirmation page is seen. When the built-in filler gets stuck (unknown layout, no form found, validation it can not fix) an AI agent can take over the
same page: see [AGENT_APPLY.md](AGENT_APPLY.md); the per-user choice is "How company-site forms are filled" (hybrid / agent / rules).

## Safety model
- Every run is live: **Start applying** really submits applications. There is no preview / dry-run mode and no approval step.
- Passwords are write-only: stored in the user's `.env` (chmod 600), never returned by the API, redacted from logs.
- The API binds to localhost, needs the token on every call, limits uploads (PDF/DOCX, 5 MB) and request rate.
- Deleting a user only renames the folder to `_deleted_<time>_<name>`.

## Parallel runs
`runtime.max_parallel_profiles` (config.yaml, default 3) caps simultaneous browsers. Each user has its own browser session, circuit
breaker, daily limits and log stream, so one user being blocked, failing or hitting a CAPTCHA does not affect the others.
Naukri may rate-limit many accounts coming from one IP: keep the cap low.

## Architecture
```mermaid
flowchart LR
  UI[React UI] -- REST + SSE --> API[/api/v1 FastAPI/]
  API --> Store[profile_store: YAML per user]
  API --> RM[RunManager: one asyncio task per run]
  RM --> Sched[Scheduler: per-profile lock + browser semaphore]
  Sched --> Agent[Agent: Playwright, matcher, Q&A]
  Agent --> DB[(SQLite WAL)]
  RM --> Bus[EventBus]
  Agent -. log records .-> Bus
  Bus -- SSE --> UI
```

## Troubleshooting
| Symptom | Fix |
|---|---|
| UI says "Cannot reach the backend" | Start `./start-backend.sh`; check the port (`--port`). |
| Token screen keeps appearing | Paste `API_TOKEN` from `.env`; if you edited it, restart the backend. |
| "missing credentials" when starting | Edit the user -> Naukri login step. |
| Status "needs you (CAPTCHA/OTP)" | Solve it in the browser window (run headed: `browser.headless: false`, local only); the run continues by itself. Headless/Docker runs cannot solve it. |
| Status "paused: block suspected" | Naukri blocked or rate-limited that account; wait, then "Reset block timer" on the card. |
| Missing Chromium | `.venv/bin/python -m playwright install chromium` |
| Port already in use | `./start-backend.sh --port 8743` / `./start-frontend.sh --port 5743` |
| Questions answered with defaults | Check Results -> Answers given; add a permanent answer for recurring ones. |

## Repeat schedule ("run again every N minutes")

On the **Run** page, pick the users and the mode, then use **Or: repeat automatically**. Type how often it should run
(5 minutes to 24 hours, in minutes or hours, or use a quick-choice button) and press **Start repeating**.

- The first round starts immediately; each round searches for new jobs and applies, then waits for the interval.
- All selected users run in parallel. A user whose previous round is still running (or who is paused, or blocked by the circuit
  breaker) is skipped for that round and picked up in the next one.
- A banner on the Dashboard and Run pages shows the schedule, the round number and a countdown; **Stop schedule** ends it
  (runs already in progress finish; use **Stop** on the user to cancel those).
- The schedule is saved in `data/auto_repeat.json` and resumes after a backend restart. Stopping it deletes the file.
- API: `GET /api/v1/auto`, `POST /api/v1/auto/start`, `POST /api/v1/auto/stop`.

## Add a user from a CV and start straight away

**Add user**: upload the CV (PDF/Word), enter the Naukri login, adjust the preferences (job titles, locations, CTC, notice, etc.), then on
the **Review** step choose what happens on **Save and start**:

- *Start searching and applying as soon as I save*: one run (profile update, search, apply, early-access "Share interest").
- *Keep repeating automatically*: every N minutes (5 to 1440, default 10). If a repeat schedule is already on, the new user joins it
  and keeps its interval (a new schedule would replace the old one). Runs always apply for real.

## Profile visibility (be found by more recruiters)

Dashboard -> **Profile visibility** (or Run kind "Analyse profile visibility", which is read-only). The agent logs in, reads live Naukri
listings for the user's own job titles and cities (up to 3 titles, 2 cities, last 15 days, about 80 listings) and counts which skills and
titles recruiters ask for. It then shows:

- **Coverage**: how much of the most-requested skills the user's real skills cover.
- **Key skills to feature**: the user's own skills, most requested first (untick any).
- **In demand, not on your CV**: skills recruiters want that the user does not list. These are **never** written anywhere; add one to
  the profile yourself only if you really have it.
- **Headline (max 250) and summary (max 1000)**: built only from CV facts (role, years floored, company, education, listed skills).
  If an LLM is configured it may polish them, but the result is discarded if it mentions a skill the user lacks or a number not in the facts.
- **More job titles to search**: common titles in the same field, added to the search keywords when ticked.

**Save** stores the choices in the user's `overrides.yaml` (`profile_update:`); the next profile update (or **Save and write to Naukri now**)
writes them to the real Naukri profile. The server refuses any skill that is not on the user's profile. The plan is kept in
`config/profiles/<user>/visibility_plan.json`.

## Running Naukri and LinkedIn side by side

Every run belongs to one **user and one site**. Different users run at the same time, and the **same user's Naukri and LinkedIn runs run at the same
time too** (each has its own browser, login session, queue and circuit breaker). What is *not* allowed is two runs of the same site for the same
user: starting a second one is refused with "already has a Naukri/LinkedIn run in progress".

- **Naukri + LinkedIn** (Run page) or **Run everyone on both sites** (Dashboard) starts a Naukri run and a LinkedIn run per user together. LinkedIn is only
  started for users who switched it on and saved a LinkedIn login.
- **Stop** is per site: stopping LinkedIn leaves the same user's Naukri run going (the API's `POST /profiles/{name}/stop?platform=linkedin`; without
  `platform` it stops every site of that user). Block timers reset per site too.
- A security check on one site (LinkedIn asks for a code) flags only that site's run as "needs you"; the other keeps working.
- The **repeat schedule** judges each site separately every round: a LinkedIn run that is still going does not hold back the user's Naukri run.
- **How many at once**: `runtime.max_parallel_profiles` (default **6**) is the number of browsers open at the same time, one per running (user, site). Three users
  on both sites = 6. Raise it if you have the RAM; extra runs wait their turn automatically. Keep LinkedIn volume low: it restricts accounts that look automated.

### Profile refresh in a repeat schedule
Before applying, every scheduled Naukri round refreshes the profile (a small headline/summary edit, e.g. a trailing "." added or removed, so Naukri
shows it as recently updated to recruiters) when the last refresh is 30 minutes old or more. Change the gap with `profile_update.refresh_every_minutes`
in `config.yaml` or a user's `overrides.yaml` (0 = before every round). LinkedIn profiles are never edited.

## The Dashboard: what is happening, why, and what you need to do

Open only the Dashboard and you can tell, for every user and site (Naukri, LinkedIn), what the agent is doing, which jobs it skipped or failed and why, and what is waiting for you.

| Section | What it shows |
|---|---|
| **Needs you** (top) | One list of everything that is blocking progress, each with its action: screening questions to answer, a CAPTCHA waiting in the browser window, Gmail not connected or expired, missing profile facts (CTC, notice period, ...) with how many jobs each blocks, login problems, company-site jobs to finish by hand, and AI problems (Claude daily limit reached, Claude not reachable). Green "Nothing needs you right now" when empty. |
| **Card, "Right now"** | The live step with an icon and elapsed time, for example *Applying: Senior Engineer at Acme · step 3/15 · 40s*. When nothing runs it says why (waiting for the next round with the time, paused, paused for safety, outside active hours, needs you). |
| **Card, "Today"** | Applied, skipped, failed, waiting for you, early-access interests shared. |
| **Why summary** | Totals for today / 7 days / 30 days, the top skip and failure reasons as bars (click one to filter the board), and applied per day. |
| **Jobs board** | Tabs with counts: Applied, Waiting for you, Skipped, Failed, Company-site, Queued. Each row has a coloured reason chip and the plain sentence; filter by text, user, site, date range or reason; paginated. Click a row for the job's own timeline, what you can do next, and Retry / Ignore / Open job / Answer question. |
| **Live activity** | New events stream in; older ones load from the stored timeline, so history survives a restart. Filter chips: Profile, Search, Apply, Questions, Early access, Company site, AI, Gmail, Errors. Pause freezes the list. |

### Reason codes

Every job that is not applied has a machine-readable `reason_code` (stored in `jobs.reason_code`), a plain `reason` and an optional `detail`. The code is worked out from the status and the recorded text by `app/runtime/reasons.py`, so every call site is covered in one place; text it does not know becomes `unknown` and the raw text is kept in `detail` (a guess is never shown as a fact). Rows written before this existed are given a code by the migration.

| Group | Codes |
|---|---|
| Skipped | `low_match_score`, `title_or_keyword_filter`, `company_excluded`, `company_not_listed`, `location_mismatch`, `salary_below_min`, `salary_above_max`, `experience_mismatch`, `already_applied`, `duplicate`, `posted_too_old`, `daily_limit_reached`, `outside_active_hours`, `external_site_disabled`, `job_type_mismatch`, `preferences_changed`, `user_skipped`, `no_apply_button`, `no_longer_accepting`, `easy_apply_disabled` |
| Failed | `page_load_failed`, `apply_button_missing`, `upload_failed`, `validation_error`, `site_blocked_automation`, `login_failed`, `session_expired`, `timeout`, `no_confirmation`, `too_many_steps`, `company_site_problem`, `form_not_opened`, `unexpected_error` |
| Needs you | `captcha`, `otp_required`, `email_verification_required`, `gmail_not_connected`, `missing_required_answer`, `missing_profile_fact` (detail = which fact), `account_creation_disabled`, `form_too_long`, `unclear_form`, `needs_manual_finish` |
| Other | `queued_for_apply`, `applied`, `company_site_pending`, `unknown` |

### Activity phases

`starting`, `idle`, `waiting_next_round`, `profile_refresh`, `searching`, `evaluating`, `applying`, `answering_questions`, `company_site_apply`, `early_access_interest`, `nvites`, `verifying_applied`, `paused`, `blocked`, `outside_active_hours`, `needs_you`. They are set where each stage begins (`app/runtime/activity.py`, fed by the existing `set_stage` and by the apply loops) and published as `activity` events.

### New API (all behind the same token, rate limit and redaction)

`GET /profiles/{name}/now` · `GET /activity?profile&platform&type&group&level&after&before&limit` · `GET /jobs/board?profile&platform&tab&reason_code&q&range&limit&offset` · `GET /jobs?...&reason_code&q&offset` · `GET /jobs/{id}/timeline` · `POST /jobs/{id}/retry` · `POST /jobs/{id}/ignore` · `GET /summary?profile&platform&range=today|7d|30d` · `GET /attention?profile`. The profile card also carries `now` and `today`.

### Privacy

The stored timeline passes through the log redactor again before it is written. Passwords, tokens, codes and email bodies are never part of an event. The dashboard only reads, except the Retry, Ignore, Answer, Connect Gmail and Pause/Resume buttons. Stored activity is pruned after 14 days or 20,000 rows.

