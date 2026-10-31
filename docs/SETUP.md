# End-to-end setup: Ollama (free AI) + local run + cloud run

> ⚠️ Automating Naukri may violate its Terms of Service and can get the account restricted. Keep limits low
> (see README). **Never commit or share `.env`** (it is git-ignored) and never paste credentials into chats, issues or logs.

Contents: [1 Prerequisites](#1-prerequisites) · [2 Install the app](#2-install-the-app) · [3 Credentials and `.env`](#3-credentials-and-env) ·
[4 Your profile and resume](#4-your-profile-and-resume) · [5 AI model](#5-ai-model-pick-one-or-chain-them) ·
[6 Run locally](#6-run-locally) · [7 Docker](#7-run-with-docker) · [8 Cloud](#8-run-in-the-cloud) ·
[9 Operating it](#9-operating-it) · [10 Troubleshooting](#10-troubleshooting)

---

## 1. Prerequisites

| Need | Why | Check |
|---|---|---|
| Python **3.11 or 3.12** | the app (3.13+ may lack wheels for Playwright's `greenlet`) | `python3 --version` |
| Git | get the code | `git --version` |
| ~1 GB free RAM for Chromium, plus ~8 GB RAM / 6 GB disk if you run an 8B model with Ollama | browser + local AI | |
| A Naukri account + your resume (PDF) | | |

## 2. Install the app

```bash
cd Naukari-Agent                 # the project folder
make install                     # creates .venv, installs requirements, downloads Chromium
make setup                       # creates config/config.yaml and .env from the examples (never overwrites)
```

No `make`? Equivalent:

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt && playwright install chromium
cp config/config.example.yaml config/config.yaml && cp .env.example .env
```

## 3. Credentials and `.env`

Open `.env` in an editor and set (no quotes, no spaces around `=`):

```dotenv
APP_ENV=local
NAUKRI_EMAIL_ME=your-naukri-login-email
NAUKRI_PASSWORD_ME=your-naukri-password
```

`me` is the profile name in `config/config.yaml`. For another person, add a profile `friend` and set
`NAUKRI_EMAIL_FRIEND` / `NAUKRI_PASSWORD_FRIEND` (variable names always derive from the profile name, upper-cased).

Where each secret lives: **only** in `.env` locally, or in your cloud's secret manager. They are never in `config.yaml`
and are redacted from logs. Lock the file: `chmod 600 .env`.

## 4. Your profile and resume

1. Put your resume at `config/resumes/me.pdf` (the path is `resume_path` in `config/config.yaml`).
2. Edit `config/profiles/me/profile_data.yaml`: this is the single source of truth for screening answers and job matching. Fill
   **truthfully**: `total_experience_years`, `current_ctc_lpa`, `expected_ctc_lpa`, `notice_period_days`, `location`,
   `preferred_locations`, `willing_to_relocate`, and every skill with its years. Add recurring answers under `custom_answers`.
3. Edit `config/config.yaml` → `search:` (keywords, locations, experience range, `min_match_score`, caps) and
   `profile_update:` (which refresh actions are on).
4. Validate: `make check` → expect `OK profile …` and `OK config …`.

## 5. AI model (pick one, or chain them)

The agent uses the AI for (a) borderline job scoring and (b) screening questions the built-in rules can't answer.
Without any AI it still works, but unknown questions are skipped. **Ollama needs no API key** because it runs on your machine. Only a
URL and model name are configured. Hosted free tiers (Groq, Gemini) do need a key.

### Option A: Ollama (free, offline, private). Default

**Step 1: install**

| OS | Command |
|---|---|
| macOS | `brew install ollama`  *(or download the app from https://ollama.com/download)* |
| Linux | `curl -fsSL https://ollama.com/install.sh \| sh` |
| Windows | run `OllamaSetup.exe` from https://ollama.com/download |

**Step 2: start the server** (the macOS/Windows app starts it automatically; otherwise):

```bash
ollama serve            # leave this terminal open; it listens on http://localhost:11434
```

**Step 3: download a model** (once, in another terminal)

```bash
ollama pull llama3.1:8b      # ~4.7 GB, needs ~8 GB RAM. Best default quality
# smaller machines:  ollama pull llama3.2:3b   (~2 GB)     or    ollama pull phi3
# alternative:       ollama pull qwen2.5:7b
```

**Step 4: verify Ollama itself**

```bash
curl http://localhost:11434/api/tags          # lists downloaded models
ollama run llama3.1:8b "Reply with the word OK"
```

**Step 5: tell the app** (defaults already match; only set what differs). In `.env`:

```dotenv
LLM_PROVIDER=ollama
NA_LLM__OLLAMA__MODEL=llama3.1:8b            # must equal a model you pulled (see `ollama list`)
NA_LLM__OLLAMA__BASE_URL=http://localhost:11434
```

**Step 6: verify end to end through the app**

```bash
.venv/bin/python -m app --llm-test
# expected:  LLM OK via chain(ollama)   reply: {"answerable": true, "answer": "Yes", "confidence": ...}
```

If it prints `LLM FAILED … ollama unreachable` the server isn't running (Step 2). A 404 means the model name isn't pulled (Step 3).

### Option B: Groq (free hosted tier, fast; best for the cloud)

1. Sign in at https://console.groq.com → **API Keys** → *Create API Key*.
2. Add to `.env`:
   ```dotenv
   GROQ_API_KEY=gsk_xxxxxxxxxxxxxxxx
   LLM_PROVIDER=groq
   # NA_LLM__GROQ__MODEL=llama-3.1-8b-instant      # change if Groq retires this model name
   ```
3. `.venv/bin/python -m app --llm-test`

### Option C: Google Gemini (free tier)

1. https://aistudio.google.com/apikey → *Create API key*.
2. `.env`: `GEMINI_API_KEY=...` and `LLM_PROVIDER=gemini`  (model default `gemini-2.5-flash`, override `NA_LLM__GEMINI__MODEL`).

### Option D: any OpenAI-compatible server (LM Studio, OpenRouter free models, vLLM)

```dotenv
LLM_PROVIDER=openai_compat
NA_LLM__OPENAI_COMPAT__BASE_URL=http://localhost:1234/v1
NA_LLM__OPENAI_COMPAT__MODEL=your-model-name
OPENAI_COMPAT_API_KEY=            # only if the server needs one
```

### Chaining (recommended): local first, hosted as backup

```dotenv
LLM_PROVIDER=ollama
NA_LLM__FALLBACK_CHAIN=[groq, gemini]
GROQ_API_KEY=...
GEMINI_API_KEY=...
```
Each provider gets a timeout and retries with backoff before the next one is tried. Providers whose key is missing are skipped.
`LLM_PROVIDER=none` = rules only.

## 6. Run locally

Do these **in order**. Do not skip the dry run.

```bash
make check                 # 1. config + credentials + profile data valid?
make dry                   # 2. FULL pass, visible browser, NOTHING is submitted for jobs (dry run)
```
During `make dry`: a Chromium window opens (the live preview). Login happens automatically; if Naukri shows a **CAPTCHA/OTP**, solve
it in the window. Cookies are then saved to `data/sessions/me/state.json` and reused (you won't be asked again for a while).

Review what it found/decided:

```bash
sqlite3 data/naukri_agent.db "select status, round(score), title, company, reason from jobs order by id desc limit 30;"
sqlite3 data/naukri_agent.db "select question, answer, source, action from qa_log order by id desc limit 30;"
tail -n 50 data/logs/agent.log          # JSON lines; console shows the same, readable
```

Go live **supervised** (visible browser, caps from config, e.g. 5 per run):

```bash
make live                                  # one full pass that REALLY applies + refreshes the profile
# or individual steps:
python -m app --once update --headed --force            # profile refresh only
python -m app --once search --headed --force            # discover + score + queue (also early-access roles)
python -m app --once apply  --live --headed --force     # apply from the queue, freshest first
```

Run continuously (scheduler, honours intervals, jitter, active hours, daily caps):

```bash
# set  search.dry_run: false  in config.yaml  (or DRY_RUN=false in .env)  once you trust it
make run                                   # or: python -m app
# background on macOS/Linux:
nohup .venv/bin/python -m app > data/daemon.out 2>&1 &     # stop with: pkill -f "python -m app"
```

Headless (no window) locally: `HEADLESS=true make run`. Naukri is stricter with headless/unauthenticated browsers (see Troubleshooting),
so keep **headed** while you build trust with the site.

**Newest first.** The apply queue is ordered by exact posted age (as precise as Naukri shows: "just now", minutes where given,
hours, days) then by match score. The search widens through `search.freshness_ladder_days` (default `[1, 3, 7]`) **only when no
relevant job is left waiting**, so fresh postings are always handled before older ones. Early-access roles join the same queue
(`search.use_early_access`).

## 7. Run with Docker

Local container (headless). Good for testing the exact image used in the cloud.

```bash
# 0. prepare files on the host
cp .env.example .env           # fill credentials (+ GROQ_API_KEY if using Groq)
cp config/config.example.yaml config/config.yaml
# 1a. agent only (hosted free LLM):
docker compose up -d --build
# 1b. agent + local Ollama container (fully offline AI):
docker compose --profile ollama up -d --build
./scripts/pull_model.sh llama3.1:8b          # downloads the model into the ollama-models volume
echo "LLM_PROVIDER=ollama" >> .env && docker compose up -d      # restart to pick it up
# 2. verify
curl http://127.0.0.1:8080/health            # {"status":"ok",...}
docker compose logs -f agent
docker compose exec agent python -m app --llm-test
```

The compose file points the agent at `http://ollama:11434` automatically. Data (DB, cookies, logs) lives in the `agent-data` volume.
**Containers are headless and can't show a CAPTCHA**, so log in once on your own machine (section 6) and copy the cookie file in:

```bash
docker compose cp data/sessions/me/state.json agent:/data/sessions/me/state.json
docker compose exec -u root agent chown agent /data/sessions/me/state.json
```

Dry run in the container first: `docker compose run --rm agent python -m app --once all --dry-run --force`.
Stop: `docker compose down` (keeps volumes) · wipe state: `docker compose down -v`.

## 8. Run in the cloud

### 8.0 Rules that apply everywhere
- **Exactly one instance** per Naukri account. Never two copies, never your laptop and the cloud at once.
- `APP_ENV=cloud` forces headless, uses `/data` for storage, and defaults the AI to Groq → Gemini (Ollama is impractical on tiny VMs).
- Seed the cloud with your **cookie file** (from a local headed login) so it isn't faced with a CAPTCHA: copy `data/sessions/me/state.json`
  to `/data/sessions/me/state.json` on the persistent volume.
- Start with `NA_SEARCH__DRY_RUN=true`; check logs; only then set it to `false`.
- Datacenter IPs and headless Chromium are more likely to be challenged or blocked by Naukri than a home connection. If you see
  `403 Access Denied`/`circuit breaker open`, the cloud route may not be viable for your account; fall back to running on your own machine.
- Secrets go in the platform's secret store; non-secret files (config.yaml, profile_data.yaml, resume) can be passed as base64 env vars that the
  image entrypoint materialises: `CONFIG_YAML_B64`, `PROFILE_DATA_B64_ME`, `RESUME_B64_ME`
  (`base64 -i file` on macOS, `base64 -w0 file` on Linux).

### 8.1 Any VPS with Docker (simplest, recommended): Ubuntu 22.04+, ≥2 GB RAM

```bash
# on the server
curl -fsSL https://get.docker.com | sh && sudo usermod -aG docker $USER && newgrp docker
git clone <your-private-repo-url> naukri-agent && cd naukri-agent     # or scp the folder
cp .env.example .env && nano .env            # NAUKRI_EMAIL_ME, NAUKRI_PASSWORD_ME, GROQ_API_KEY, API_TOKEN=<random>
cp config/config.example.yaml config/config.yaml && nano config/config.yaml
# upload resume + profile data from your laptop:  scp config/resumes/me.pdf user@server:~/naukri-agent/config/resumes/
#                                                  scp config/profiles/me/profile_data.yaml user@server:~/naukri-agent/config/profiles/me/
docker compose up -d --build
docker compose cp ~/state.json agent:/data/sessions/me/state.json             # after scp'ing your cookie file
docker compose exec -u root agent chown -R agent /data
docker compose exec agent python -m app --llm-test
docker compose exec agent python -m app --once all --dry-run --force          # dry-run in the cloud env
curl -H "Authorization: Bearer $API_TOKEN" http://127.0.0.1:8080/status
```
Set `NA_SEARCH__DRY_RUN=false` in `.env`, then `docker compose up -d`. The container restarts automatically (`restart: unless-stopped`).
Reach the API remotely through an SSH tunnel: `ssh -L 8080:127.0.0.1:8080 user@server`. Don't expose port 8080 publicly.
Want Ollama on the server? Needs ≥8 GB RAM: `docker compose --profile ollama up -d` + `./scripts/pull_model.sh llama3.2:3b` and `LLM_PROVIDER=ollama`.

### 8.2 Render (paid instance with disk): `deploy/render.yaml`
1. Push the repo (private) to GitHub → Render → *New* → *Blueprint* → select the repo.
2. Fill the `sync: false` env vars: `NAUKRI_EMAIL_ME`, `NAUKRI_PASSWORD_ME`, `GROQ_API_KEY`, `CONFIG_YAML_B64`, `PROFILE_DATA_B64_ME`, `RESUME_B64_ME`.
3. After deploy, upload `state.json` to the disk via Render Shell: paste it into `/data/sessions/me/state.json`.
4. Check `https://<service>.onrender.com/health`.

### 8.3 Railway
1. New project → *Deploy from GitHub repo* (uses `deploy/railway.json` + Dockerfile).
2. *Variables*: `APP_ENV=cloud`, credentials, `GROQ_API_KEY`, `API_TOKEN`, `CONFIG_YAML_B64`, `PROFILE_DATA_B64_ME`, `RESUME_B64_ME`, `NA_SEARCH__DRY_RUN=true`.
3. *Volumes* → add one mounted at `/data`. Upload `state.json` into it with the Railway shell.

### 8.4 Fly.io
```bash
fly launch --no-deploy --copy-config -c deploy/fly.toml      # edit app name first
fly volumes create agent_data --size 1 --region bom
fly secrets set NAUKRI_EMAIL_ME=... NAUKRI_PASSWORD_ME=... GROQ_API_KEY=... API_TOKEN=$(openssl rand -hex 24) \
  CONFIG_YAML_B64="$(base64 -i config/config.yaml)" PROFILE_DATA_B64_ME="$(base64 -i config/profiles/me/profile_data.yaml)" \
  RESUME_B64_ME="$(base64 -i config/resumes/me.pdf)"
fly deploy -c deploy/fly.toml
fly ssh sftp shell      # then: put data/sessions/me/state.json /data/sessions/me/state.json
fly logs
```

### 8.5 AWS
**ECS Fargate** (`deploy/aws/ecs-task-definition.json`):
```bash
aws ecr create-repository --repository-name naukri-agent
docker build -t naukri-agent . && docker tag naukri-agent ACCOUNT.dkr.ecr.REGION.amazonaws.com/naukri-agent:latest
aws ecr get-login-password | docker login --username AWS --password-stdin ACCOUNT.dkr.ecr.REGION.amazonaws.com
docker push ACCOUNT.dkr.ecr.REGION.amazonaws.com/naukri-agent:latest
# create an EFS file system + access point, store secrets in Secrets Manager / SSM, fill the ARNs in the task definition
aws ecs register-task-definition --cli-input-json file://deploy/aws/ecs-task-definition.json
aws ecs create-service --cluster default --service-name naukri-agent --task-definition naukri-agent --desired-count 1 --launch-type FARGATE \
  --network-configuration "awsvpcConfiguration={subnets=[subnet-xxx],securityGroups=[sg-xxx],assignPublicIp=ENABLED}"
```
**EC2**: launch a `t3.small` (Ubuntu), then follow **8.1**.

### 8.6 Google Cloud
**VM (recommended)**: `gcloud compute instances create naukri-agent --machine-type e2-small --image-family ubuntu-2204-lts --image-project ubuntu-os-cloud`, SSH in, follow **8.1**.
**Cloud Run Job** (one pass per trigger, state on a GCS bucket): edit `deploy/gcp/cloudrun-job.yaml`, then
```bash
gcloud artifacts repositories create naukri --repository-format docker --location REGION
gcloud builds submit --tag REGION-docker.pkg.dev/PROJECT/naukri/naukri-agent:latest .
for s in naukri-email-me naukri-password-me groq-api-key naukri-config-b64 naukri-profile-me-b64; do gcloud secrets create $s --data-file=-; done   # paste each value, Ctrl-D
gcloud run jobs replace deploy/gcp/cloudrun-job.yaml --region REGION
gcloud run jobs execute naukri-agent --region REGION --wait         # test once
# then create the Cloud Scheduler trigger (command at the top of the yaml)
```
Copy `state.json` into the bucket under `sessions/me/state.json`.

### 8.7 Azure Container Apps
Follow the `az` commands at the top of `deploy/azure/containerapp.yaml` (resource group → environment → storage share → app), push the image to ACR
(`az acr build -r YOURREGISTRY -t naukri-agent:latest .`), keep `minReplicas = maxReplicas = 1`, and copy `state.json` onto the Azure Files share.

### 8.8 GitHub Actions cron (no server)
`.github/workflows/naukri-agent.yml`: use a **private** repo. Add secrets `CONFIG_YAML`, `PROFILE_DATA_ME`, `NAUKRI_EMAIL_ME`, `NAUKRI_PASSWORD_ME`,
`GROQ_API_KEY` (Settings → Secrets and variables → Actions). Trigger once manually (*Actions → naukri-agent → Run workflow*, `live=false`).
Set repo variable `NAUKRI_LIVE=true` to make scheduled runs real. State is kept through `actions/cache`; CAPTCHAs can't be solved there.

## 9. Operating it

Control API (cloud: on; local: set `api.enabled: true` and `API_TOKEN` in `.env`):

```bash
H="Authorization: Bearer $API_TOKEN"; U=http://127.0.0.1:8080
curl $U/health
curl -H "$H" $U/status                                   # next runs, breaker state, last outcomes
curl -H "$H" -X POST $U/agent/pause                      # /agent/resume, /agent/stop, /agent/start
curl -H "$H" -X POST "$U/run?kind=all&profile=me"        # run now (409 if busy)
curl -H "$H" "$U/jobs?status=queued&limit=20"            # applied | queued | skipped | external | needs_review | failed
curl -H "$H" "$U/qa?limit=20"                            # every question + answer given
curl -H "$H" "$U/logs?n=50"
curl -H "$H" -X POST $U/agent/reset-breaker
```
Emergency stop: `pkill -f "python -m app"` (local) · `docker compose stop agent` · or `POST /agent/stop`.
Optional alerts: set `notify.telegram|slack|email.enabled: true` in `config.yaml` plus the matching env vars from `.env.example`.

## 10. Troubleshooting

| Symptom | Cause / fix |
|---|---|
| **"Oops! Something went wrong. Please reload…"** on a job page | Handled automatically: the agent reloads with backoff (3×), tries the alternate (tracking) URL, then re-opens naukri.com and retries. If it still fails the job stays `queued` and is retried next run; in search it is simply re-discovered. Persistent cases: look for `Naukri error page` warnings in the log; slow down (`delay_*_seconds`). |
| `403 Access Denied` / `circuit breaker open` | Naukri's edge blocked the request (common for headless/unauthenticated/datacenter traffic). Use headed mode on your own network, wait out the cooldown, or `POST /agent/reset-breaker` after fixing the cause. Don't hammer. |
| `LLM FAILED … ollama unreachable` | `ollama serve` not running, or in Docker use `NA_LLM__OLLAMA__BASE_URL=http://ollama:11434`. |
| `ollama HTTP 404` | model not pulled: `ollama pull <name>`; the name must match `NA_LLM__OLLAMA__MODEL` (`ollama list`). |
| `LLM provider 'groq' skipped: env var … not set` | add the key to `.env` (no quotes) / the cloud secret store, restart. |
| Questions always skipped | no AI or low confidence: run `--llm-test`; check `qa_log`; add `custom_answers`; use a bigger model. |
| `login form not found` / 0 listings | selectors drifted: fix `app/naukri/selectors.py` or `config/selectors.override.yaml`. |
| CAPTCHA/OTP each run | log in headed once; keep one instance only; lower frequency. |
| `greenlet` build failure | use Python 3.11/3.12. |
| Nothing is applied | `dry_run` is still `true` (default!). Use `--live` or set `DRY_RUN=false`; also check daily caps in `config.yaml`. |
