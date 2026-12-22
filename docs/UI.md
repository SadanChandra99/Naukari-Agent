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
| **Dashboard** | One card per user: status, applied today / total / queued, Start (dry-run), Stop, Pause schedule, Edit. Live activity feed. Banner when something needs setting up (browser, Ollama, API key). |
| **Add / Edit user** | 1 upload a CV (auto-fills name, skills, titles) or type a name, 2 Naukri login (write-only), 3 preferences, 4 review + "allow to apply for real". |
| **Run** | Tick users, choose the action, choose Dry-run or LIVE. All ticked users run **in parallel**; each has its own progress panel and Stop button. |
| **Results** | Applied / skipped / all jobs with filters and CSV export; "Answers given" lists every question the agent answered and from which source, with "make permanent". |

(Screenshots: add `docs/img/*.png` here.)

## Parameters you set per user
Current / expected CTC (LPA), notice period (0 = immediate), serving notice, willing to relocate, current city, preferred and search
locations (first = primary), job titles, experience range, minimum salary, minimum match score, words and companies to avoid, apply on
company sites, daily/per-run limits, allowed-to-apply-for-real. Unset values use defaults: **15 LPA, expected = current, immediate
joiner, relocate yes, Hyderabad first**. They are saved in `config/profiles/<user>/profile_data.yaml` and `overrides.yaml` and apply to
the **next run** without a restart.

## Safety model
- Dry-run is the default everywhere. LIVE needs (1) the user approved, (2) `LIVE` typed in the UI, (3) `confirm_live` in the API.
- New users are created **unapproved**; an unapproved user can never submit, whatever the run mode says.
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
