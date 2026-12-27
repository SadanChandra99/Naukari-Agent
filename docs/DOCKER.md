# Run Naukri Agent anywhere: Docker, Podman, Windows, macOS, Linux

## 1. Docker / Podman (recommended - nothing else to install)

```
docker compose up -d          # Podman:  podman compose up -d
```
Open **http://localhost:8742**. The access token is printed once in the logs: `docker compose logs agent` (it is also kept in the data volume, so it
never changes). Add users, upload CVs, enter Naukri / LinkedIn logins and press Start - all from the web UI.

No compose? One command works too:
```
docker run -d --name naukri-agent -p 127.0.0.1:8742:8000 -p 127.0.0.1:6080:6080 --shm-size=1g \
  --add-host host.docker.internal:host-gateway -v agent-config:/app/config -v agent-data:/data \
  ghcr.io/sadanchandra99/naukari-agent:latest
```
(`docker compose up -d --build` builds the image from this folder instead of pulling it.)

What is inside the one image: the backend, the web UI, Chromium, and a virtual screen with a web viewer. Your data lives in two volumes
(`agent-config`: config + users + resumes, `agent-data`: database, sessions, logs, proof screenshots) and survives upgrades
(`docker compose pull && docker compose up -d`).

### Ollama (free local AI for screening questions)
- **Ollama already installed on your PC (Windows/macOS)?** It is found automatically through `host.docker.internal` (Podman: `host.containers.internal`).
  One-time: Ollama must listen beyond localhost. Windows: Settings -> System -> About -> Advanced system settings -> Environment Variables -> add
  `OLLAMA_HOST` = `0.0.0.0`, then quit and restart Ollama. (macOS: `launchctl setenv OLLAMA_HOST 0.0.0.0`, restart Ollama.)
- **A different model is installed?** If `llama3.1:8b` is missing but you have another chat model, that one is used - no multi-GB download.
  Pick a model yourself with `OLLAMA_MODEL=...` in `.env`.
- **No Ollama?** `docker compose --profile ollama up -d` runs it in a container (first start downloads the model, ~5 GB). Or set
  `LLM_PROVIDER=groq` / `gemini` + the API key in `.env`, or `LLM_PROVIDER=none` for rules only.
- If Ollama cannot be reached the agent still works with your profile rules; the log says what to fix.

### Seeing the browser (CAPTCHA, LinkedIn security check, Teach mode, Connect Gmail)
The browser runs on a virtual screen. Watch and use it at **http://localhost:6080/vnc.html?autoconnect=1&resize=scale**. Set `VNC_PASSWORD` in `.env`
to protect it. Teach mode, Connect Gmail and CAPTCHA prompts open their window there.

### Settings (all optional, in a `.env` next to docker-compose.yml)
`API_TOKEN`, `VNC_PASSWORD`, `OLLAMA_URL`, `OLLAMA_MODEL`, `LLM_PROVIDER`, `GROQ_API_KEY`, `GEMINI_API_KEY`, `TZ`, `DASHBOARD_HOST_PORT`, `VNC_HOST_PORT`,
`DASHBOARD_BIND=0.0.0.0` (open the UI to your network; the default is this machine only - do this only on a network you trust).

### Your own files
Use the UI to upload a CV / resume. To use a resume file you already have: `docker cp my_cv.pdf naukri-agent:/app/config/resumes/` (compose:
`docker compose cp my_cv.pdf agent:/app/config/resumes/`) and point the user's resume at `config/resumes/my_cv.pdf`.
Back up: `docker run --rm -v naukri-agent_agent-data:/d -v "$PWD":/b alpine tar czf /b/agent-data.tgz -C /d .` (same for `agent-config`).

## 2. Windows without Docker
Install **Python 3.12** (tick "Add python.exe to PATH") and **Node.js 18+ LTS**, then double-click **`start.bat`** (or `python scripts\launch.py`).
It creates the environment, installs packages and Chromium, builds the UI, starts the backend and opens http://localhost:8742. Ollama installed
on Windows is used directly (no extra setup).

## 3. macOS / Linux without Docker
`./start.sh` (same as above). The older two-terminal scripts `./start-backend.sh` + `./start-frontend.sh` still work (developer mode, hot reload).

## Troubleshooting
| Symptom | Fix |
|---|---|
| `exec /entrypoint.sh: no such file or directory` (Windows build) | A CRLF checkout. `git pull` (the repo now forces LF in `.gitattributes`) or `git config core.autocrlf false`, re-clone, rebuild. Pulling the published image avoids this entirely. |
| Compose warns `The "xyz" variable is not set` | A `$` in your `.env` is read by compose as a variable: write it as `$$`. (Passwords you enter in the web UI are not affected.) |
| Port already in use | `DASHBOARD_HOST_PORT=8800` in `.env`, `docker compose up -d`. |
| UI asks for a token | `docker compose logs agent` shows it (or `docker compose exec agent cat /data/api_token`). |
| Ollama not found from the container | Windows/macOS: set `OLLAMA_HOST=0.0.0.0` and restart Ollama. Linux: the bridge gateway is tried automatically. Podman: `OLLAMA_URL=http://host.containers.internal:11434`. |
| Chromium crashes in the container | keep `shm_size: 1gb` (compose already sets it); for `docker run` add `--shm-size=1g`. |
| Apple Silicon / Windows on ARM | the published image is multi-architecture (amd64 + arm64). |
