# Naukri Agent

A local-first, cloud-deployable agent that **refreshes your Naukri profile**, **finds and applies to matching jobs**,
and **answers screening/chatbot questions** with a free (offline or free-tier) LLM.

> ## ⚠️ Disclaimer — read first
> Automating Naukri.com **may violate its Terms of Service** and can lead to **account restrictions or bans**.
> You use this software at your own risk. Be conservative:
> - Keep intervals long (profile refresh ≥ 12 h, search ≥ 4 h, apply ≥ 2 h) and daily limits low (≤ 15 applications/day).
> - Keep `active_hours`, `jitter_minutes` and the circuit breaker enabled.
> - Never put untrue information in headlines, summaries or answers. The agent only answers from your `profile_data.yaml`.
> - Every run is live (there is no dry-run mode): applications are really submitted. Keep the daily caps modest at first and review the logs.
>
> This project does **not** solve or bypass CAPTCHAs. When one appears it pauses (headed: waits for you) and notifies you.

---


## Run it from the start (any machine)

**Owner's guide, step by step: run natively, run in a Podman/Docker container, redeploy after a change, build and publish a new image, and share it with others: [docs/RUN_AND_SHARE.md](docs/RUN_AND_SHARE.md).**

**New here? Read [GETTING_STARTED.md](GETTING_STARTED.md): a short step-by-step for Windows and macOS.**

### 1. Get the latest code
```bash
git clone https://github.com/SadanChandra99/Naukari-Agent.git
cd Naukari-Agent
```
No Git? On GitHub press **Code, Download ZIP**, unzip it and open that folder.
Already have it and want the **updated code**? Inside the folder: `git pull` (see "Updating" below).

### 2. Start it (pick one; nothing else needs installing first)

| Your computer | Do this |
|---|---|
| **Windows** | Double-click **`start.bat`** |
| **macOS** | Double-click **`start.command`** (first time: right-click, Open) or run `./start.sh` |
| **Linux** | Run `./start.sh` |
| **Backend in Docker/Podman, UI + Chromium on your computer** | Double-click **`start-container.bat`** / **`start-container.command`**, or run `./start-container.sh` (Docker Desktop or Podman must be running) |
| **Everything inside Docker** | `docker compose up -d`, then open http://localhost:8742 (token: `docker compose logs agent`) |

No Python, Node.js, admin rights or `py` launcher are needed. The first start downloads a private Python 3.12 (into `.runtime/`), the packages and
Chromium (about 250 MB, a few minutes), then opens the app in your browser **already signed in**. Later starts take a few seconds.
Nothing is installed system-wide; delete the folder to remove everything. If you have Ollama it is found automatically.

### 3. First use (in the browser)
The app starts **empty**: no config file and no users.
1. **Settings** (optional): AI model and time zone.
2. **Add user**: upload your CV (PDF/DOCX); the agent builds your profile and search settings from it. Enter **your own** Naukri (and optionally LinkedIn) email and password, then CTC, notice period and locations.
3. **Run** (or Dashboard, **Start**): it applies for real. Watch the **Dashboard**: what the agent is doing right now, why jobs were skipped or failed, and everything that needs you (see docs/UI.md), and the Chromium window on your desktop.
Everything is stored per user in `config/profiles/<name>/` (logins in a private `.env` there). Nothing personal is global or committed to git.

### Backend in a container, UI on your computer (`start-container.*`)
Starts the backend in Docker/Podman, then serves the web UI on your computer at http://localhost:5742, signed in. No token to copy: the project's `.env`
holds one `API_TOKEN`, the container is started with it and the UI reads the same file. The agent's **Chromium opens on your own desktop, as when running
natively** (CAPTCHA, Teach mode, Gmail sign-in work in that window): `start-container.*` also starts a small browser server on your computer that the container drives.
No VNC (`--container-browser` keeps the browser inside the container, viewable at http://localhost:6080). `start-ui.*` runs only the UI for a backend that already
runs (`--backend URL`). A specific branch's image: `./start-container.sh --image ghcr.io/sadanchandra99/naukari-agent:<branch-name>`.

### Updating to the latest code
| How you run it | Update |
|---|---|
| `start.bat` / `start.sh` / `start.command` | Close it, `git pull`, start it again. It installs new packages and rebuilds the UI by itself when needed. |
| `start-container.*` | `git pull`, then start it again. It pulls the new image (or builds it if none is published yet). Force a rebuild: `docker compose up -d --build`. |
| `docker compose up -d` | `git pull && docker compose pull && docker compose up -d` |
| The published image (the launcher, or the double-click files in `share/`) | `naukri-agent update`. It pulls the newest image from Docker Hub, keeps all data and starts again. A normal double-click start does **not** fetch a newer image, and nobody is notified automatically: after you publish, tell people to run it. The full journey (change, push, merge, build, Docker Hub, tell, update) is in [docs/RUN_AND_SHARE.md](docs/RUN_AND_SHARE.md), section 7. |
Your users, logins and data are kept (`config/profiles/`, `data/`, or the Docker volumes). Start fresh: close the app and delete `.venv` and `.runtime`.

### Stopping
Press **Ctrl+C** in the window (or close it). A container backend keeps running until `docker compose down`. Problems: [docs/DOCKER.md](docs/DOCKER.md).

### Developer mode (hot reload; needs your own Python 3.11-3.13 and Node.js 18+)
```bash
./start-backend.sh      # terminal 1: API on http://127.0.0.1:8742
./start-frontend.sh     # terminal 2: UI with hot reload on http://localhost:5742 (opens signed in)
```
Details, architecture and troubleshooting: **[docs/UI.md](docs/UI.md)**; step by step for every platform and cloud: **[docs/SETUP.md](docs/SETUP.md)**.

## LinkedIn (optional, per user)
The same agent can also apply on **LinkedIn** (Easy Apply, plus "Apply" jobs that open the employer's own site, filled from your profile data).
It is read-only on your LinkedIn profile, asks you in **Needs your input** instead of guessing, and is switched on per user (Edit user ->
LinkedIn). **Read the risk note first** (automation can get a LinkedIn account restricted): [docs/LINKEDIN.md](docs/LINKEDIN.md).

## Company-site accounts, Gmail codes and the AI choice
Optional, per user: the email / password to use on company career sites, and a mailbox the agent can read verification links and codes from ([docs/GMAIL.md](docs/GMAIL.md)).
Fill in `share/.env` (copy `share/.env.example`) or use Edit user -> Company sites. The AI (Claude CLI with a 250-calls-a-day default budget, Ollama, OpenAI, Anthropic, Gemini, Groq, or none = rules only) is chosen on the Settings page: [docs/AGENT_APPLY.md](docs/AGENT_APPLY.md).

## Manual setup with your own Python (advanced; the one-click start above does all this for you)

No coding, Claude or AI account is needed. The "AI" part is **Ollama**, a free program that runs on your own computer;
the agent starts it and downloads the model by itself.

### Step 0: what you need
- A computer with **8 GB RAM or more** (4 GB works with a smaller model) and ~10 GB free disk.
- **Python 3.11, 3.12 or 3.13**. Download it from https://www.python.org/downloads/.
  On Windows tick **"Add python.exe to PATH"** in the installer. Check with: `python --version`.
- Your **Naukri email and password**, your **resume** (PDF or DOCX) and about 10 minutes.

### Step 1: get the project
Copy the project folder to your computer (or `git clone` it), then open a terminal **inside that folder**:
- Windows: open the folder in File Explorer, click the address bar, type `powershell`, press Enter.
- macOS: right-click the folder, "New Terminal at Folder".

### Step 2: one-command setup
```
python scripts/setup.py
```
(on macOS/Linux you may need `python3`). Answer `Y` when asked. It will, in order:
1. create a private Python environment in `.venv`, 2. install the packages, 3. install the Chromium browser,
4. create `config/config.yaml` and `.env`, 5. **install Ollama and download an AI model that fits your RAM**
(a few GB, one time; use `--no-ollama` to skip it).

### Step 3: open the app and add yourself (nothing to edit by hand)
Start the backend and the UI (`./start.sh`, `start.bat` or `docker compose up -d`) and open the address it prints.
The app starts **empty**: no users and no config file. In the browser:
1. **Settings** (optional): pick the AI model and your time zone. Machine-level only.
2. **Add user**: upload your CV. The agent reads it and builds your profile data and search settings.
3. Enter **your own** Naukri (and optionally LinkedIn) email and password, then your CTC, notice period and locations.

Everything is stored per user in `config/profiles/<name>/` (profile data, settings, resume, and the logins in a private `.env`).
Several people can be added; each one only ever uses their own login and details. No login is shared or global.

### Step 4: check, then run
Use the Python inside `.venv` (Windows: `.venv\Scripts\python`, macOS/Linux: `.venv/bin/python`):
```
.venv\Scripts\python -m app --check                              # 1. validates your files
.venv\Scripts\python -m app --once all --headed --force           # 2. REAL: updates profile, applies, shares interest in early-access roles
```
The first time, Naukri may show an OTP or CAPTCHA: solve it in the browser window; the session is then saved.
Results: the console log, the `data/logs` folder, and Naukri's own page https://www.naukri.com/myapply/historypage.

### Step 5: confirm the applications really went through
```
.venv\Scripts\python scripts/verify_applied.py me          # add more profile names to check several
```
It compares what the agent recorded as applied with Naukri's Applies page and lists anything it cannot find.

### Many users: one folder per person
Every sub-folder of `config/profiles/` is a user, and the **folder name is the user name** (use it with `--profile <name>`).
No `config.yaml` edit is needed.

```bash
python scripts/add_user.py ~/Downloads/Jane_Doe_CV.pdf --email jane@x.com --password '...'   # name is read from the CV
# -> config/profiles/Jane_Doe/{resume.pdf, profile_data.yaml, .env}
# edit profile_data.yaml (truthfully), optionally add overrides.yaml (see config/profiles/_template/)
python -m app --check --profile Jane_Doe
python scripts/run_all.py            # one parallel agent per enabled user (add --dashboard for the web UI)
```
Per-user files: `profile_data.yaml` (required), the resume (any `.pdf/.docx/.doc`, `resume.*` preferred), `overrides.yaml`
(`search:`, `profile_update:`, `enabled: false` to pause), `.env` (`NAUKRI_EMAIL`, `NAUKRI_PASSWORD`). Entries in
`config.yaml` `profiles:` still work and win field by field. Folders starting with `_` or `.` are ignored.
Personal folders are git-ignored.

### Drop a CV, get a user (inbox watcher)
```bash
python -m app.onboarding --watch          # or: python scripts/run_all.py --watch   (+ all existing users)
cp ~/Downloads/Jane_Doe_CV.pdf config/resumes/inbox/
```
For each new `.pdf`/`.docx` (processed once it stops changing; duplicates are detected by hash) the agent:
1. extracts name, contact, experience, skills (years only from roles that use them), education - heuristics + optional LLM pass
   whose output must appear verbatim in the CV;
2. creates `config/profiles/<Name_From_CV>/` with `profile_data.yaml`, `resume.*`, `.env`, `overrides.yaml`,
   `extraction_report.json`, `onboarding_state.json` (re-dropping a CV for an existing user writes `profile_data.proposed.yaml`
   and never overwrites your edits);
3. needs `NAUKRI_EMAIL` / `NAUKRI_PASSWORD` in that folder's `.env` (otherwise state `awaiting_credentials` + notification);
4. logs in, and fills **empty** Naukri sections (resume, headline, summary, skills, employment, education) - existing text is
   never overwritten; with `onboarding.register_if_missing: true` it also tries registration (OTP/CAPTCHA still need you:
   run with `--headed`);
5. starts that user's agent, which applies for real. Review `profile_data.yaml` and add what a CV cannot hold (CTC, notice period, relocation:
   never guessed; jobs that ask for them are skipped until you do).
Flags: `--once` (process the inbox now), `--no-naukri` (extract only), `--headed`. Settings: `onboarding:` in `config.yaml`.
The Naukri registration / employment / education form selectors are best-effort: do one headed run and tune `selectors.py`.

### Per-user answers (CTC, notice period, relocation)
These facts are not in a CV, so each user's `profile_data.yaml` holds them and the agent answers Naukri / company-form
questions from it automatically (CTC, notice period, "can you join immediately", serving notice, relocation, preferred locations):
```bash
python scripts/set_answers.py Jane_Doe        # prompts; or pass --current-ctc 12 --expected-ctc 18 --notice-days 30 --relocate yes
python -m app --check --profile Jane_Doe      # warns about anything still unset
```
**Nothing here is guessed.** A CV cannot contain current / expected CTC or notice period, so they stay **unset** until the user
enters them (UI: Edit user -> Preferences). A screening question that needs an unset fact is not answered and that job is skipped,
instead of being answered with a made-up number. The same goes for a skill that is listed without a duration ("how many years?").
Search titles, cities and the experience range come from the user's own CV (any profession) and are editable; the global config holds
only neutral defaults. New CV users apply live immediately.
Unanswerable questions: profile rules -> cache -> LLM -> `qa.unanswerable_policy` (default `skip_job`; `use_default` fills generic
answers instead, override them in `qa.default_answers`).
Add one-off answers under `custom_answers` (regex -> answer); they always win.

### Running two profiles at once
Open **two terminals** and run `--profile me` in one and `--profile friend` in the other. They are independent.

### Run it automatically every few hours
Drop `--once all --force` and just run `.venv\Scripts\python -m app`; it stays open and repeats on the schedule in `config.yaml`.

### If something goes wrong
| Problem | Fix |
|---|---|
| `python` not found | Reinstall Python and tick "Add to PATH", or use `py` (Windows) / `python3` (macOS, Linux). |
| `Ollama is not installed` in the log | Run `python scripts/setup.py` again, or install from https://ollama.com/download. Without it the agent still runs but skips questions it cannot answer by rules. |
| Model is slow or the PC freezes | Use a smaller one: `ollama pull llama3.2:3b` and set `llm.ollama.model: llama3.2:3b` in `config/config.yaml`. |
| `missing credentials for profile` | Check the names in `.env` match the profile name (`NAUKRI_EMAIL_<NAME>`). |
| CAPTCHA / OTP | Solve it in the visible browser window. Keep `browser.headless: false` for the first run. |
| Wants a hosted AI instead of Ollama | Put `GROQ_API_KEY` or `GEMINI_API_KEY` in `.env` and set `llm.provider: groq` (or `gemini`). Free tiers. |

---

## Run in Docker or Podman (with a web dashboard)

One container runs an always-on agent for **every enabled profile** (in parallel), plus a second container runs Ollama.
Your existing `config/` folder and `.env` are **mounted** (not baked into the image), so personal data and passwords never
end up inside it. Saved Naukri sessions and the database live in `./data`.

```bash
# 1. fill in .env (NAUKRI_EMAIL_ME / NAUKRI_PASSWORD_ME, and _FRIEND if used). Optional: DASHBOARD_TOKEN=<password>
# 2. build + start (Docker:)           docker compose up -d --build
#                (Podman:)             podman compose up -d --build        # or: podman-compose up -d --build
# 3. first start downloads the AI model (a few GB, once):   docker compose logs -f ollama
# 4. open the dashboard in Chrome:      http://localhost:8088          (with a password: http://localhost:8088/?token=<password>)
```
The dashboard refreshes every 10 s and shows: totals per profile, jobs **applied** (with links to the Naukri postings),
the latest job activity and skip reasons, every chatbot question with the answer given, run history and the live log.
JSON endpoints: `/api/summary`, `/api/applied`, `/api/recent`, `/api/qa`, `/api/runs`, `/api/logs`, `/health`.

- Port 8088 busy? Set `DASHBOARD_HOST_PORT=<other>` in `.env`.
- **Stop / start:** `docker compose stop` / `docker compose start`. **Logs:** `docker compose logs -f agent`.
- **Use from another computer:** set `DASHBOARD_BIND=0.0.0.0` **and** a `DASHBOARD_TOKEN` in `.env` (never expose it without one).
- **First login in a container is headless:** if Naukri asks for an OTP/CAPTCHA you cannot see it. Easiest: log in once on your
  own computer (`python -m app --once update --headed --force`), then copy `data/sessions/` into the `./data/` folder used by the
  container; the saved cookies are reused.
- **Smaller PC:** put `OLLAMA_MODEL=llama3.2:3b` in `.env`.
- **Build only the image:** `docker build -t naukri-agent .` / `podman build -t naukri-agent .`

## Architecture

```
scheduler.py (APScheduler: intervals, jitter, active hours, daily run cap, pause/stop)
   └─ agent.py  (orchestrator; circuit breaker; global error handler; retries)
        ├─ naukri/login.py          session reuse → login → CAPTCHA/OTP handling
        ├─ naukri/profile_updater   headline / summary / skills / resume / timestamp  (each switchable)
        ├─ naukri/job_search.py     search + recommended → parse cards/detail (BeautifulSoup, testable offline)
        ├─ ai/matcher.py            hard filters → rule score → LLM only for borderline → queue in SQLite
        └─ naukri/job_apply.py      drain queue → click Apply → chatbot loop → ai/qa_agent.py
ai/qa_agent.py   custom answers → rules → cache → LLM (truthful, JSON) → policy (skip_job | use_default | pause_and_notify)
ai/provider.py   LLMProvider + fallback chain (ollama | groq | gemini | openai_compat | none) with timeouts/retries
db/              SQLite: jobs (dedupe per profile), qa_cache, qa_log, run_log, kv (rotation index, breaker state)
api/server.py    FastAPI control plane (token-protected) + /health
notify/          Telegram, Slack webhook, email
naukri/selectors.py   EVERY Naukri selector, with fallbacks + YAML override
```

**Search and apply are decoupled.** The search step scores jobs and stores passing ones as `queued` in SQLite; the apply
step drains that queue within `max_applications_per_run` / `max_applications_per_day`. Jobs are unique per
`(profile, job_id)`, so nothing is applied to twice.

## Assumptions (change in config if wrong)

- Python 3.11+, fully async. One browser job at a time (a lock serialises runs, also across profiles).
- Experience, CTC and salary are in **years** and **LPA** (lakhs per annum).
- "Apply on company site" jobs are filled by the built-in form filler and, when that gets stuck, by an optional AI agent (`search.external_mode`,
  default `hybrid`; see [docs/AGENT_APPLY.md](docs/AGENT_APPLY.md)). Set it to `rules` for no AI calls on company sites.
- A job whose salary is not disclosed is **not** rejected by the salary filter.
- Naukri selectors are best-effort and **will drift**. Expect to tune `app/naukri/selectors.py` (or
  `config/selectors.override.yaml`) after your first headed run.
- Whitelisted companies get +10 score; `whitelist_only: true` makes the whitelist exclusive.

---

## Quick start (local)

```bash
# 1. install (creates .venv, installs deps + Chromium). Needs Python 3.11/3.12 (not 3.15 – greenlet wheels).
make install
make setup                      # copies config.example.yaml -> config/config.yaml and .env.example -> .env

# 2. credentials: edit .env
#      NAUKRI_EMAIL_ME=...   NAUKRI_PASSWORD_ME=...

# 3. your data: edit config/profiles/me/profile_data.yaml (truthful!) and drop your resume at config/resumes/me.pdf
#    then adjust search keywords/locations/salary in config/config.yaml

# 4. LLM (free & offline): install Ollama from https://ollama.com/download, then
ollama pull llama3.1:8b         # or: make pull-model MODEL=qwen2.5:7b

# 5. validate, then run once with a visible browser
make check
make live                       # one full pass, visible browser (applies for real)
```

Without `make`: `python -m app --check`, `python -m app --once all --headed --force`.

### CLI

| Command | What it does |
|---|---|
| `python -m app` | daemon: scheduler (+ control API if `api.enabled`) |
| `python -m app --once all\|update\|search\|apply` | one pass then exit (cron, CI, Cloud Run Jobs). Honors active hours/run cap unless `--force` |
| `--profile me --profile friend` / `--profile me,friend` / `--profile all` | run profiles **in sequence** |
| `--headed` | show the browser (rejected when `APP_ENV=cloud`) |
| `--check` | validate config, profile data and credentials, then exit |

## First-run checklist

1. [ ] `make check` prints `OK profile …` and `OK config …` (credentials + profile data valid).
2. [ ] Remember: every run is live and really submits applications. Set conservative caps first (step 8).
3. [ ] `make live` with a **headed** browser. Log in; if CAPTCHA/OTP appears, solve it — cookies are saved to
       `data/sessions/me/state.json` and reused afterwards.
4. [ ] Watch the log: login detected? listings found? If `0 found` or `login form not found`, fix selectors (see Troubleshooting).
5. [ ] Inspect what was found and queued: `sqlite3 data/naukri_agent.db "select score,title,company,status,reason from jobs order by id desc limit 30"`.
       Tune `min_match_score`, keywords, `exclude_keywords` until the queue looks right.
6. [ ] Run `make update` once (profile refresh) and check your Naukri profile shows a sensible headline/last-updated.
7. [ ] Review Q&A decisions: `sqlite3 data/naukri_agent.db "select question,answer,source,action from qa_log order by id desc"`.
       Add recurring answers under `custom_answers` in `profile_data.yaml`. Pick `qa.unanswerable_policy`.
8. [ ] Set conservative limits: `max_applications_per_day ≤ 15`, `max_applications_per_run ≤ 5`, active hours on.
9. [ ] Verify the applications on Naukri, then start the daemon: `make run`.

---

## Configuration

- `config/config.yaml` (from `config.example.yaml`, fully commented) + `.env` for secrets. **Environment variables override YAML.**
- Any key: `NA_<SECTION>__<KEY>=value` (value parsed as YAML), e.g. `NA_LLM__PROVIDER=groq`, `NA_SEARCH__MIN_MATCH_SCORE=80`,
  `NA_SEARCH__KEYWORDS="[Go Developer, Rust Developer]"`, `NA_LLM__OLLAMA__BASE_URL=http://ollama:11434`.
  Shortcuts: `APP_ENV`, `ACTIVE_PROFILE`, `LLM_PROVIDER`, `HEADLESS`, `CONFIG_FILE`.
- Typos in `config.yaml` are rejected at startup (unknown keys are errors).
- Passwords/keys are only ever read from env and are redacted from all logs.

### Profile refresh actions

`profile_update.actions` toggles: `edit_headline`, `update_summary`, `add_skills`, `remove_skills`, `reupload_resume`,
`touch_timestamp`. Headlines/summaries rotate through the variants **you** list (all must be true). With fewer than two
variants it alternates a trailing period. `add_skills` only adds skills that also exist in `profile_data.yaml`.

### Job matching

1. **Hard filters**: exclude/include keywords, blacklist/whitelist, freshness, experience range, salary range, location
   (with Bangalore/Bengaluru-style aliases), job type, external-apply.
2. **Rule score (0–100)**: skills 55 %, title 15 %, experience 20 %, location 10 % (+10 whitelist bonus).
3. **LLM score** only when the rule score is within `±borderline_margin` of `min_match_score`; final = 0.4·rule + 0.6·LLM.
   If no LLM is available the rule score decides.

### Screening questions

Order: `custom_answers` → built-in rules (notice period → bucket option, CTC, years per skill, total experience,
location, relocation, company, role, education, contact) → DB cache → LLM → policy.
The LLM prompt contains only your career data (contact details are excluded unless `qa.share_contact_with_llm`), demands
truthful, data-only answers, and returns `{answerable, answer, confidence}`. Answers must match the offered options and
exceed `qa.min_confidence`, else the policy applies:

| `unanswerable_policy` | behaviour |
|---|---|
| `skip_job` (default) | abandon this application, status `skipped` |
| `use_default` | use `qa.default_answers` (text/textarea/number/yes_no); missing default → skip |
| `pause_and_notify` | notify you; headed mode waits `wait_for_manual_seconds` for you to answer in the browser; headless marks `needs_review` |

Every question and answer is stored in `qa_log` (also `GET /qa`).

---

## LLM providers (all free)

Set `llm.provider` (or `LLM_PROVIDER`) and optionally `llm.fallback_chain`, e.g. `[groq, gemini]`.

| Provider | Setup |
|---|---|
| `ollama` (default, offline) | install Ollama, `ollama pull llama3.1:8b` (or `qwen2.5:7b`, `phi3`); `llm.ollama.base_url` / `model` |
| `groq` | free key at console.groq.com → `GROQ_API_KEY`; `llm.groq.model` |
| `gemini` | free key at aistudio.google.com → `GEMINI_API_KEY`; `llm.gemini.model` |
| `openai_compat` | LM Studio / OpenRouter free models / vLLM: `base_url`, `model`, `OPENAI_COMPAT_API_KEY` |
| `none` | rules only — profile refresh and rule-answerable flows still work |

Providers lacking an API key are skipped with a warning; if none remain, the agent drops to rules-only mode. Each call has
`timeout_seconds` and `retries` with exponential backoff before moving down the chain.
Model names on free tiers change over time — if you see HTTP 404/400 from a provider, update `model:`.

## Local ↔ cloud

Single switch: `APP_ENV=local|cloud` (the `environments:` block in `config.yaml` is merged on top).

| | local | cloud |
|---|---|---|
| browser | headed or headless | **headless forced** |
| LLM default | Ollama @ localhost | Groq → Gemini fallback |
| storage | `./data` | `/data` (mount a persistent volume) |
| API | off | on (needs `API_TOKEN`) |

Nothing else changes; same code, same image.

## Docker

```bash
cp .env.example .env && cp config/config.example.yaml config/config.yaml   # edit both
docker compose up -d --build                         # agent + hosted free LLM (set GROQ_API_KEY)
# fully offline LLM instead:
docker compose --profile ollama up -d --build
./scripts/pull_model.sh llama3.1:8b                  # downloads the model into the ollama-models volume
# and set LLM_PROVIDER=ollama in .env
curl localhost:8080/health
```
Volumes: `./config` → `/app/config` (config, profiles, resumes) and `agent-data` → `/data` (DB, cookies, logs).
Containers can't show a browser, so **log in once locally (headed)** to solve any CAPTCHA, then copy
`data/sessions/<profile>/state.json` into the volume if you want the cloud to start already logged in.

### Config on platforms without file mounts

The image entrypoint materialises base64 env vars (non-secret files only; credentials stay in secret env vars):
`CONFIG_YAML_B64` → `config.yaml`, `PROFILE_DATA_B64_<NAME>` → `profiles/<name>/profile_data.yaml`,
`RESUME_B64_<NAME>` → `resumes/<name>.pdf`. Generate with `base64 -i file` (macOS) / `base64 -w0 file` (Linux).
Set `resume_path: config/resumes/<name>.pdf` in the profile.

## Cloud deployment

Always run **exactly one** instance per Naukri account. Every run is live; start with small daily caps.
Config files for all of these are in `deploy/`.

**Docker on any VPS** (Hetzner, DigitalOcean, EC2, …): install Docker, clone, create `.env` + `config/config.yaml`, then
`docker compose up -d --build`. Put it behind your own TLS proxy if you expose the API (or keep `127.0.0.1`, the default).

**Render** – `deploy/render.yaml` (paid instance; needs a persistent disk). New → Blueprint → set the secret env vars.

**Railway** – New project → deploy from repo (uses `deploy/railway.json`, Dockerfile). Add a **Volume** mounted at `/data`,
set env vars (`APP_ENV=cloud`, secrets, `CONFIG_YAML_B64`, …).

**Fly.io** – `deploy/fly.toml`: `fly launch --no-deploy --copy-config -c deploy/fly.toml`, `fly volumes create agent_data --size 1`,
`fly secrets set …` (commands at the top of the file), `fly deploy -c deploy/fly.toml`.

**AWS** – *ECS Fargate:* push the image to ECR, create an EFS file system (mounted at `/data`), store secrets in
Secrets Manager / SSM, register `deploy/aws/ecs-task-definition.json`, run it as a service with `desiredCount: 1`.
*EC2:* a `t3.small`, Docker + the compose flow above.

**GCP** – *VM (recommended for the daemon):* an e2-small with Docker + compose flow; use a persistent disk.
*Cloud Run Job:* `deploy/gcp/cloudrun-job.yaml` runs `--once all` per execution with a GCS-mounted `/data`, triggered by Cloud
Scheduler (commands at the top of the file).

**Azure Container Apps** – `deploy/azure/containerapp.yaml` with an Azure Files share at `/data`, `minReplicas: maxReplicas: 1`.

**GitHub Actions cron (lightweight)** – `.github/workflows/naukri-agent.yml` runs one pass on a schedule, restoring/saving
`data/` via `actions/cache`. Use a **private** repo and store config as secrets (see header of the workflow). It runs
live (it really applies) on each scheduled or manual run.
Caveat: no CAPTCHA solving there, and the cache can be evicted after 7 idle days.

## Control API

Enabled with `api.enabled: true`; every endpoint except `/health` needs `Authorization: Bearer $API_TOKEN`. The app refuses to
start the API without a token. Docs/OpenAPI endpoints are disabled.

```bash
H="Authorization: Bearer $API_TOKEN"
curl localhost:8080/health
curl -H "$H" localhost:8080/status
curl -H "$H" -X POST localhost:8080/agent/pause        # also /agent/resume, /agent/stop, /agent/start
curl -H "$H" -X POST "localhost:8080/run?kind=search&profile=me"      # trigger now (409 if busy)
curl -H "$H" "localhost:8080/logs?n=50"
curl -H "$H" "localhost:8080/jobs?status=queued&limit=20"             # applied|queued|skipped|external|needs_review|failed
curl -H "$H" "localhost:8080/qa?limit=20"
curl -H "$H" -X POST "localhost:8080/profile/active?name=friend"      # switch active profile
curl -H "$H" -X POST localhost:8080/agent/reset-breaker
```

## Add a friend's profile

1. In `config.yaml` add under `profiles:` `- name: friend`, `resume_path`, `profile_data_path`, and optional `search:` /
   `profile_update:` overrides (merged over the global blocks).
2. Create `config/profiles/friend/profile_data.yaml` (copy `me`'s) and their resume in `config/resumes/`.
3. Add `NAUKRI_EMAIL_FRIEND` / `NAUKRI_PASSWORD_FRIEND` to `.env`.
4. Run: `python -m app --once all --profile friend`, or in sequence `--profile me,friend` / `--profile all`, or switch the
   daemon with `ACTIVE_PROFILE=friend` / `POST /profile/active`. Each profile has its own cookies
   (`data/sessions/<name>/`), dedupe list, daily counters and Q&A cache.

Only use accounts you own or have explicit permission to operate.

## Reliability and safety features

- Session reuse; re-login on expiry; CAPTCHA/OTP → notify + (headed) wait / (headless) stop.
- Human-like pacing: random delays, per-keystroke typing, jittered schedule, active hours/days, daily run cap.
- Retries with exponential backoff; global error handler; **circuit breaker** (N consecutive failures, or immediately on
  403/429/"access denied") pauses all runs for `breaker_cooldown_hours`; persisted in the DB; `POST /agent/reset-breaker`.
- Secrets never logged (value-based redaction) or committed (`.gitignore`); cookie file is `chmod 600`.
- Rotating JSON logs in `data/logs/agent.log` + readable console output.

## Tests

```bash
make test        # or: .venv/bin/python -m pytest
```
Covers config loading/overrides, the matcher (filters, scoring, LLM borderline blending), Q&A rules/cache/policies, and the
Naukri listing/detail parsers using mocked HTML pages. Playwright interaction code (login, apply chatbot) needs the live
site and is verified through a headed run.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `login form not found` / `0 listings` | Selectors drifted. Run headed (`make live`), inspect the element, add the new selector at the **top** of the key in `config/selectors.override.yaml`. |
| CAPTCHA/OTP every run | Log in headed once so cookies persist; lower frequency; check you are not running two copies. |
| `circuit breaker open` | A block or repeated failures were detected. Inspect logs, wait, or `POST /agent/reset-breaker`. Reduce limits. |
| `ollama unreachable` | `ollama serve` running? In Docker use `NA_LLM__OLLAMA__BASE_URL=http://ollama:11434` and the `ollama` profile. `ollama pull <model>`. |
| `LLM provider 'groq' skipped: env var … not set` | Set `GROQ_API_KEY`/`GEMINI_API_KEY`; otherwise the agent runs rules-only. |
| Everything is `skipped` with `score < 70` | Lower `min_match_score`, add keywords/skills, or check `profile_data.yaml` skills. |
| Jobs skipped `location mismatch` | Add the city to `search.locations` or `preferred_locations`. |
| Questions always `skip_job` | See `qa_log`; add `custom_answers` or switch the policy. Small models (phi3) are weaker — try `qwen2.5:7b`. |
| `--headed is not allowed with APP_ENV=cloud` | Cloud is headless by design; use `APP_ENV=local` on your machine. |
| `greenlet` build failure on install | Use Python 3.11/3.12 (very new Python versions lack wheels). |
| Chromium crashes in Docker | Keep `shm_size: 1gb` (compose) / ≥1 GB RAM. |
| `database is locked` on network shares | Point `NA_STORAGE__DB_PATH` to a local disk path; keep only cookies on the share. |

## Project layout

```
app/            main.py scheduler.py agent.py config.py safety.py logging_setup.py util.py jobs.py errors.py
  naukri/       selectors.py browser.py login.py profile_updater.py job_search.py job_apply.py
  ai/           provider.py ollama.py groq.py gemini.py openai_compat.py qa_agent.py matcher.py
  db/           models.py repository.py
  notify/       telegram.py slack.py email.py
  api/          server.py
config/         config.example.yaml  profiles/<name>/profile_data.yaml  resumes/
deploy/         render.yaml railway.json fly.toml aws/ gcp/ azure/      .github/workflows/naukri-agent.yml
scripts/        pull_model.sh entrypoint.sh      tests/      Dockerfile docker-compose.yml Makefile
```
