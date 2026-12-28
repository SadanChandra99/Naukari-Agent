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

## 1b. Backend in the container, UI on this computer (one click)
Double-click **`start-container.bat`** / **`start-container.command`** or run **`./start-container.sh`**. It
1. makes sure `.env` has an `API_TOKEN` (created once, never in any config or build),
2. runs `docker compose up -d` (Podman: `podman compose`) with that token; if the image cannot be pulled it builds it from this folder,
3. waits until the backend answers, then serves the pre-built UI from your own computer at http://localhost:5742 and opens the browser at
   `http://localhost:5742/#token=...` (a #fragment is never sent over the network; the UI keeps the token and clears the address bar).

The local UI forwards `/api/*` to the container (`http://127.0.0.1:8742`), so there is no CORS setup and no backend URL baked into the UI.
Needs no Python or Node.js either (the script fetches its own Python). Options: `--backend URL`, `--port N`, `--no-browser`, `--token T`.
`start-ui.bat` / `./start-ui.sh` start only the UI, for a backend you started yourself or on another machine (`--backend http://host:8742`);
the token is then read from `.env`, `data/api_token`, or asked from the running container.
**The agent's Chromium opens on your own desktop, as when running natively (no VNC).** `start-container.*` also starts a Playwright browser
server on this computer (`scripts/browser_worker.py`, localhost only, protected by a random secret path stored as `BROWSER_WORKER_TOKEN` in `.env`);
the container connects to it (`host.docker.internal:9323`), so every window the agent opens (applying, Teach mode, Connect Gmail, CAPTCHAs) is a
normal Chromium window here. The resume and other files the agent uploads are sent to that browser automatically. Chromium (~150 MB) is
downloaded once. The Dashboard's setup check shows **Browser on your computer: OK**. To keep the browser inside the container instead (headless
servers), pass `--container-browser` and watch it at http://localhost:6080/vnc.html?autoconnect=1&resize=scale.
To run the build of a **specific branch**: every branch is published as `ghcr.io/sadanchandra99/naukari-agent:<branch-name>` (slashes become `-`),
so `./start-container.sh --image ghcr.io/sadanchandra99/naukari-agent:feature-docker-windows` (or `AGENT_IMAGE=... docker compose up -d`) runs it.
Stop the backend with `docker compose down` (your users and data stay in the volumes).

## 2. Windows without Docker (one click)
Double-click **`start.bat`**. You do **not** need Python, Node.js, the `py` launcher or admin rights: the script downloads the tiny `uv` tool,
which fetches a private Python 3.12 into `.runtime\`, builds `.venv`, installs the packages and Chromium, starts the backend and opens
http://localhost:8742 already signed in. The web UI ships pre-built. Python from elsewhere on the PC is never used, so a wrong or broken
install cannot interfere. Ollama installed on Windows is used directly (no extra setup).
First start downloads about 250 MB; later starts take seconds. If a download is blocked (proxy / antivirus / no internet) the window says what
failed; use Docker instead.

## 3. macOS / Linux without Docker (one command)
`./start.sh` (macOS: double-click `start.command`). It does the same as `start.bat`. The older two-terminal scripts `./start-backend.sh` +
`./start-frontend.sh` are developer mode (hot reload, needs Python and Node.js).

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
| `start.bat` closes at once / says it cannot download | Open it from a normal Explorer window (not a zip preview). Check the internet / VPN / proxy and antivirus, then run it again. It resumes where it stopped. |
| Start fresh | Close the app and delete `.venv` and `.runtime` (your users in `config\profiles` and `data` are kept), then run `start.bat` again. |
