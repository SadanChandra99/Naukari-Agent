# End-user launcher (one command)

`launcher/naukri-agent.sh` (macOS, Linux) and `launcher/naukri-agent.ps1` (Windows) are baked into the image. The image prints them:

    docker run --rm docker.io/<user>/naukri-agent host-launcher | sh              # macOS / Linux
    docker run --rm docker.io/<user>/naukri-agent host-launcher-ps1 | Out-String | iex         # Windows PowerShell

Always use the fully qualified `docker.io/...` name: Podman cannot guess the registry for a short name (it would prompt or fail). (`__DEFAULT_IMAGE__` inside the scripts is replaced by the image's own name, set at build time with `--build-arg IMAGE_NAME=...`; the publish
workflow does that.) Started from the pipe, the launcher copies itself into `~/.naukri-agent/`, adds a `naukri-agent` command and a Desktop
icon, then carries on. Later: `naukri-agent [start|stop|update|status|uninstall] [--yes] [--no-open]`.

## What `start` does
1. Finds a working container engine (Docker, else Podman; starts Docker Desktop / the Podman machine; offers a one-time Podman install).
2. Finds an open-source **Chromium** (never Google Chrome): an installed one, else downloads the pinned build into `~/.naukri-agent/chromium`
   and checks its SHA-256 (a mismatch deletes the file and aborts).
3. Starts that Chromium with `--remote-debugging-port=<free port from 9222> --user-data-dir=~/.naukri-agent/chromium-profile` and waits for it.
4. Runs the container (`--restart unless-stopped --stop-timeout 60`, volumes `naukri-agent-data` / `naukri-agent-config`), dashboard on
   `127.0.0.1:<free port from 8742>`, and waits for `/api/v1/health`.
5. Opens `http://localhost:<port>/#token=<token>` (the token is read from the container).

Ports are remembered in `~/.naukri-agent/state`, so the address stays the same.

## Why it is built this way
* A container cannot open windows on the user's desktop, so Chromium runs on the host and the container drives it over DevTools.
* macOS/Windows: the container reaches the host through `host.docker.internal`; the debug port listens on 127.0.0.1 only.
* Linux: the container uses `--network host` so it reaches Chromium on 127.0.0.1 without exposing the debug port to the network; the dashboard
  binds 127.0.0.1 (`WEB_HOST`). The image's HEALTHCHECK looks at :8000, so on Linux with another `WEB_PORT` the engine may show "unhealthy";
  the launcher does its own health check and ignores that.
* `stop` order: `POST /api/v1/system/quiesce` (stops the schedule and every run, each closes its own browser windows) -> quit that Chromium
  (SIGTERM, then SIGKILL after 10 s; only processes using our profile folder) -> `stop -t 60` + `rm` the container. Data volumes are never touched
  except by `uninstall` after an explicit yes.
* Optional AI keys: put them in `~/.naukri-agent/.env` (passed with `--env-file`).

## Updating the pinned Chromium
Edit the `PIN_*` lines in `naukri-agent.sh` and `$ChromiumUrl/$ChromiumSha256/$ChromiumPin` in `naukri-agent.ps1`. Revisions come from
`https://commondatastorage.googleapis.com/chromium-browser-snapshots/<Mac_Arm|Mac|Win_x64|Linux_x64>/<revision>/` (pick one near the current
stable `chromium_main_branch_position` from https://chromiumdash.appspot.com/fetch_releases?channel=Stable&platform=Mac&num=1). Compute the
SHA-256 of the downloaded zip and compare the MD5 with the bucket's own metadata. Linux arm64 has no pinned build: it needs a system Chromium.

## Tests
`tests/test_launcher.py` runs the shell launcher against fake docker/curl/open/pkill/lsof programs (flags, ports, Linux host network, checksum,
stop order, self-install, uninstall safety). `shellcheck -s sh launcher/naukri-agent.sh` is clean. The PowerShell launcher parses with
PowerShell 7 but has not been run on Windows.
