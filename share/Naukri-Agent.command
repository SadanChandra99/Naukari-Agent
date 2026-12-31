#!/bin/sh
# Naukri Agent - host launcher for macOS and Linux (POSIX sh; the Windows one is naukri-agent.ps1).
#
#   naukri-agent            start everything (first run also installs what is missing) and open the dashboard
#   naukri-agent stop       stop all runs, close the agent's Chromium, then stop the container (your data stays)
#   naukri-agent update     pull the newest version, keep all data, start again
#   naukri-agent status     what is running, and what to do if something is not
#   naukri-agent uninstall  stop and remove it (asks before deleting your data)
#   options: --yes (answer yes to questions)  --no-open (do not open the dashboard)
#
# What it does: makes sure Docker or Podman works, makes sure an open-source Chromium (blue icon, never Google Chrome) is available,
# starts that Chromium on YOUR screen with a private debugging port (127.0.0.1 only), starts the backend + dashboard container, waits until
# both answer, and opens the dashboard already signed in. A container cannot open windows on your desktop, which is why Chromium runs here.
set -eu

DEFAULT_IMAGE="docker.io/sadanchandra99/naukri-agent:latest"   # replaced with the real image name when the image prints this file (this must stay the ONLY occurrence)
case "$DEFAULT_IMAGE" in __DEFAULT_*) DEFAULT_IMAGE="naukri-agent:latest" ;; esac   # not printed by an image (a checkout): a local default
IMAGE="${NAUKRI_IMAGE:-$DEFAULT_IMAGE}"
HOME_DIR="${NAUKRI_HOME:-$HOME/.naukri-agent}"
CONTAINER="${NAUKRI_CONTAINER:-naukri-agent}"
DATA_VOLUME="${NAUKRI_DATA_VOLUME:-naukri-agent-data}"
CONFIG_VOLUME="${NAUKRI_CONFIG_VOLUME:-naukri-agent-config}"
PROFILE_DIR="$HOME_DIR/chromium-profile"
STATE_FILE="$HOME_DIR/state"
DEFAULT_DASH_PORT=8742
DEFAULT_CDP_PORT=9222
OS="${NAUKRI_UNAME:-$(uname -s)}"
ARCH="${NAUKRI_ARCH:-$(uname -m)}"

# ---- the pinned open-source Chromium builds (from the official Chromium snapshot bucket, ~Chromium 159 stable). One place to update. ----
SNAP="https://commondatastorage.googleapis.com/chromium-browser-snapshots"
PIN_DARWIN_ARM64="Mac_Arm/1739876/chrome-mac.zip 7e3ba9bc8065d2f4616727fcacc47c6e48dea6f682cb9e6f62a655e826811880"
PIN_DARWIN_X86_64="Mac/1739889/chrome-mac.zip 66e2fc1327bebdfbfc2bb7e36387d708494c20308b3b12436a5ebba0aa4cab13"
PIN_LINUX_X86_64="Linux_x64/1739867/chrome-linux.zip e3dc14d0c796c4cff0a2e67e1d2d384a5228ab7e6adb4d4822d813772e4b8b4b"

ASSUME_YES=0
OPEN_DASH=1
ENGINE=""

say()  { printf '%s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die()  { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

ask_yes() {  # ask_yes "question"  (default: no; with --yes always yes; no terminal = no)
  [ "$ASSUME_YES" = 1 ] && return 0
  if (: </dev/tty) 2>/dev/null; then   # a real terminal is available (also when this script was piped into sh)
    printf '%s [y/N] ' "$1" >/dev/tty
    read -r a </dev/tty || a=n
    case "$a" in y|Y|yes|YES) return 0 ;; esac
  fi
  return 1
}

have() { command -v "$1" >/dev/null 2>&1; }

sha256_of() {
  if have shasum; then shasum -a 256 "$1" | cut -d' ' -f1
  elif have sha256sum; then sha256sum "$1" | cut -d' ' -f1
  else openssl dgst -sha256 "$1" | sed 's/^.*= //'; fi
}

# ---------------------------------------------------------------- state (ports are remembered, so the dashboard address stays the same)
state_get() { [ -f "$STATE_FILE" ] && sed -n "s/^$1=//p" "$STATE_FILE" | tail -1 || true; }
state_set() {
  mkdir -p "$HOME_DIR"; touch "$STATE_FILE"
  grep -v "^$1=" "$STATE_FILE" > "$STATE_FILE.tmp" 2>/dev/null || true
  printf '%s=%s\n' "$1" "$2" >> "$STATE_FILE.tmp"; mv "$STATE_FILE.tmp" "$STATE_FILE"
}

port_busy() {  # 0 = something is listening on 127.0.0.1:$1
  if have lsof; then [ -n "$(lsof -nP -iTCP:"$1" -sTCP:LISTEN 2>/dev/null)" ] && return 0 || return 1; fi
  if have ss; then ss -ltn 2>/dev/null | grep -q "[:.]$1 " && return 0 || return 1; fi
  if have nc; then nc -z 127.0.0.1 "$1" >/dev/null 2>&1 && return 0 || return 1; fi
  return 1
}
free_port() {  # free_port <first>   -> first free port at or after it
  p=$1
  while port_busy "$p"; do p=$((p + 1)); [ "$p" -lt $(($1 + 50)) ] || die "no free port found near $1"; done
  printf '%s' "$p"
}

# ---------------------------------------------------------------- container engine (Docker or Podman)
engine_works() { "$1" info >/dev/null 2>&1; }

ensure_engine() {
  if [ -n "${NAUKRI_ENGINE:-}" ]; then
    have "$NAUKRI_ENGINE" || die "the container engine '$NAUKRI_ENGINE' was not found"
    engine_works "$NAUKRI_ENGINE" || die "'$NAUKRI_ENGINE' is installed but not running"
    ENGINE=$NAUKRI_ENGINE; return 0
  fi
  for e in docker podman; do
    have "$e" && engine_works "$e" && { ENGINE=$e; return 0; }
  done
  if have docker; then   # installed but not started: Docker Desktop
    if [ "$OS" = Darwin ]; then
      say "Starting Docker Desktop (this can take a minute)..."
      open -a Docker >/dev/null 2>&1 || true
      i=0; while [ $i -lt "${NAUKRI_ENGINE_WAIT:-45}" ]; do engine_works docker && { ENGINE=docker; return 0; }; sleep 2; i=$((i + 1)); done
    fi
  fi
  if have podman; then   # installed, but its virtual machine (macOS) is not running
    if [ "$OS" = Darwin ]; then
      if ! podman machine list --format '{{.Name}}' 2>/dev/null | grep -q .; then
        if ask_yes "Podman needs a one-time setup (downloads about 1 GB). Do it now?"; then podman machine init; else die "Podman is not set up: run  podman machine init"; fi
      fi
      say "Starting Podman..."
      podman machine start >/dev/null 2>&1 || true
      engine_works podman && { ENGINE=podman; return 0; }
    fi
  fi
  if ! have docker && ! have podman; then
    if [ "$OS" = Darwin ] && have brew && ask_yes "Neither Docker nor Podman is installed. Install Podman (free) with Homebrew now?"; then
      brew install podman && podman machine init && podman machine start && engine_works podman && { ENGINE=podman; return 0; }
    fi
    die "You need Docker or Podman first (one-time install), then run this again.
  macOS:   brew install podman        or Docker Desktop: https://www.docker.com/products/docker-desktop/
  Linux:   sudo apt install podman    (or: https://docs.docker.com/engine/install/)
  Note: Docker Desktop can need a paid licence at companies; Podman is free."
  fi
  die "Docker/Podman is installed but not running (or you are not allowed to use it). Start it and run this again:
  Docker Desktop (Mac/Windows): open the Docker app and wait until it says it is running
  Podman (Mac/Windows):         podman machine start
  Linux Docker:                 sudo systemctl start docker     and, once:  sudo usermod -aG docker \$USER   (then log out and in)
  Linux Podman:                 nothing to start; check that  podman info  works"
}

# ---------------------------------------------------------------- the launcher installs itself (when started from the image: docker run ... | sh)
self_install() {
  [ -f "$0" ] && return 0   # started from a file (already installed, or run from a checkout): nothing to install
  mkdir -p "$HOME_DIR"
  say "Installing the launcher into $HOME_DIR ..."
  "$ENGINE" image inspect "$IMAGE" >/dev/null 2>&1 || "$ENGINE" pull "$IMAGE" >/dev/null || die "could not download $IMAGE (check your internet connection, and that the image is public)"
  "$ENGINE" run --rm "$IMAGE" host-launcher > "$HOME_DIR/naukri-agent.new" || die "could not copy the launcher out of the image"
  mv "$HOME_DIR/naukri-agent.new" "$HOME_DIR/naukri-agent"; chmod +x "$HOME_DIR/naukri-agent"
  for d in "$HOME/.local/bin" "/usr/local/bin"; do   # a short `naukri-agent` command, only where we can write without sudo
    if [ -d "$d" ] && [ -w "$d" ] && ln -sf "$HOME_DIR/naukri-agent" "$d/naukri-agent" 2>/dev/null; then
      case ":$PATH:" in *":$d:"*) ;; *) say "Note: $d is not on your PATH yet. Until it is, start with  $HOME_DIR/naukri-agent  (or the Desktop icon)." ;; esac
      break
    fi
  done
  if [ "$OS" = Darwin ] && [ -d "$HOME/Desktop" ]; then   # double-click to start next time
    printf '#!/bin/sh\nexec "%s/naukri-agent" start\n' "$HOME_DIR" > "$HOME/Desktop/Naukri Agent.command"; chmod +x "$HOME/Desktop/Naukri Agent.command"
  fi
  exec "$HOME_DIR/naukri-agent" "$@"
}

# ---------------------------------------------------------------- Chromium
pin_for_this_machine() {
  case "$OS/$ARCH" in
    Darwin/arm64)            echo "$PIN_DARWIN_ARM64" ;;
    Darwin/x86_64)           echo "$PIN_DARWIN_X86_64" ;;
    Linux/x86_64|Linux/amd64) echo "$PIN_LINUX_X86_64" ;;
    *) echo "" ;;
  esac
}

find_chromium() {  # prints the executable (or .app on macOS) of an installed open-source Chromium; never Google Chrome
  [ -n "${NAUKRI_CHROMIUM:-}" ] && [ -e "$NAUKRI_CHROMIUM" ] && { echo "$NAUKRI_CHROMIUM"; return 0; }
  if [ "$OS" = Darwin ]; then
    for c in "$HOME_DIR/chromium/chrome-mac/Chromium.app" "/Applications/Chromium.app" "$HOME/Applications/Chromium.app"; do
      [ -d "$c" ] && { echo "$c"; return 0; }
    done
  else
    [ -x "$HOME_DIR/chromium/chrome-linux/chrome" ] && { echo "$HOME_DIR/chromium/chrome-linux/chrome"; return 0; }
    for c in chromium chromium-browser; do have "$c" && { command -v "$c"; return 0; }; done
  fi
  return 1
}

download_chromium() {
  pin=$(pin_for_this_machine)
  [ -n "$pin" ] || die "No Chromium download is available for $OS/$ARCH. Install Chromium (Linux: sudo apt install chromium) and run this again."
  path=${pin% *}; want=${pin#* }
  case "$want" in __SHA*) die "this launcher has no checksum pinned for $OS/$ARCH" ;; esac
  say "Downloading Chromium (about 200 MB, one time)..."
  mkdir -p "$HOME_DIR/tmp"
  zip="$HOME_DIR/tmp/chromium.zip"
  curl -fL --progress-bar --retry 3 --connect-timeout 20 -o "$zip" "$SNAP/$path" || { rm -f "$zip"; die "the Chromium download failed (check your internet connection)"; }
  got=$(sha256_of "$zip")
  if [ "$got" != "$want" ]; then
    rm -f "$zip"
    die "the downloaded Chromium does not match its checksum, so it was deleted and NOT used.
  expected $want
  got      $got"
  fi
  rm -rf "$HOME_DIR/chromium.new"; mkdir -p "$HOME_DIR/chromium.new"
  unzip -q "$zip" -d "$HOME_DIR/chromium.new" || die "could not unpack Chromium"
  rm -rf "$HOME_DIR/chromium"; mv "$HOME_DIR/chromium.new" "$HOME_DIR/chromium"; rm -f "$zip"
  echo "$path" > "$HOME_DIR/chromium/.pin"
  [ "$OS" = Darwin ] && xattr -cr "$HOME_DIR/chromium" 2>/dev/null || true
  [ "$OS" = Linux ] && chmod +x "$HOME_DIR/chromium/chrome-linux/chrome" 2>/dev/null || true
}

ensure_chromium() {
  pin=$(pin_for_this_machine); want=""; [ -n "$pin" ] && want=${pin% *}
  if [ -f "$HOME_DIR/chromium/.pin" ] && [ -n "$want" ] && [ "$(cat "$HOME_DIR/chromium/.pin")" != "$want" ] && [ -z "${NAUKRI_CHROMIUM:-}" ]; then
    say "A newer Chromium is pinned: replacing the downloaded one."; rm -rf "$HOME_DIR/chromium"
  fi
  CHROMIUM=$(find_chromium) || { download_chromium; CHROMIUM=$(find_chromium) || die "Chromium could not be set up"; }
}

cdp_up() { curl -fs -m 3 "http://127.0.0.1:$1/json/version" >/dev/null 2>&1; }
chromium_pids() { pgrep -f "user-data-dir=$PROFILE_DIR" 2>/dev/null || true; }

start_chromium() {
  CDP_PORT=$(state_get cdp_port)
  if [ -n "$CDP_PORT" ] && cdp_up "$CDP_PORT" && [ -n "$(chromium_pids)" ]; then say "Chromium is already running (port $CDP_PORT)."; return 0; fi
  CDP_PORT=$(free_port "$DEFAULT_CDP_PORT"); state_set cdp_port "$CDP_PORT"
  mkdir -p "$PROFILE_DIR"
  say "Starting Chromium..."
  if [ "$OS" = Darwin ]; then
    open -na "$CHROMIUM" --args --remote-debugging-port="$CDP_PORT" --enable-automation --user-data-dir="$PROFILE_DIR" --no-first-run --no-default-browser-check
  else
    nohup "$CHROMIUM" --remote-debugging-port="$CDP_PORT" --enable-automation --user-data-dir="$PROFILE_DIR" --no-first-run --no-default-browser-check >"$HOME_DIR/chromium.log" 2>&1 &
  fi
  i=0
  while [ $i -lt 60 ]; do cdp_up "$CDP_PORT" && return 0; sleep 2; i=$((i + 1)); done
  die "Chromium did not answer on port $CDP_PORT. Close any Chromium windows of the agent and run this again."
}

stop_chromium() {
  [ -n "$(chromium_pids)" ] || return 0
  say "Closing the agent's Chromium..."
  pkill -TERM -f "user-data-dir=$PROFILE_DIR" 2>/dev/null || true
  i=0; while [ $i -lt 10 ] && [ -n "$(chromium_pids)" ]; do sleep 1; i=$((i + 1)); done
  [ -z "$(chromium_pids)" ] || pkill -KILL -f "user-data-dir=$PROFILE_DIR" 2>/dev/null || true
}

# ---------------------------------------------------------------- container
container_running() { [ "$("$ENGINE" inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)" = true ]; }
container_exists()  { "$ENGINE" inspect "$CONTAINER" >/dev/null 2>&1; }
dash_up() { curl -fs -m 3 "http://127.0.0.1:$1/api/v1/health" >/dev/null 2>&1; }
read_token() { "$ENGINE" exec "$CONTAINER" cat /data/api_token 2>/dev/null | tr -d '\r\n' || true; }

sync_user_env() {
  # A ".env" filled in next to this script (the share folder) is copied to the launcher's own folder, so starting from the Desktop icon uses it too.
  [ -f "$0" ] || return 0
  d=$(cd "$(dirname "$0")" 2>/dev/null && pwd) || return 0
  [ "$d" != "$HOME_DIR" ] && [ -f "$d/.env" ] || return 0
  mkdir -p "$HOME_DIR" && cp "$d/.env" "$HOME_DIR/.env" && chmod 600 "$HOME_DIR/.env" || true
}

start_container() {
  DASH_PORT=$(state_get dash_port)
  if container_running && [ -n "$DASH_PORT" ] && dash_up "$DASH_PORT"; then say "The agent is already running."; return 0; fi
  container_exists && "$ENGINE" rm -f "$CONTAINER" >/dev/null 2>&1 || true
  DASH_PORT=$(free_port "${NAUKRI_DASHBOARD_PORT:-${DASH_PORT:-$DEFAULT_DASH_PORT}}"); state_set dash_port "$DASH_PORT"
  "$ENGINE" image inspect "$IMAGE" >/dev/null 2>&1 || { say "Downloading the agent (one time)..."; "$ENGINE" pull "$IMAGE" >/dev/null || die "could not download $IMAGE"; }
  sync_user_env
  set --; [ -f "$HOME_DIR/.env" ] && set -- -v "$HOME_DIR/.env":/app/share/.env:ro   # the user's own details (share/.env), read-only inside the container
  say "Starting the agent..."
  if [ "$OS" = Linux ]; then
    # Linux: share the host network, so the container reaches Chromium's private port on 127.0.0.1 and the dashboard stays on 127.0.0.1 only
    "$ENGINE" run -d --name "$CONTAINER" --restart unless-stopped --stop-timeout 60 --network host "$@" \
      -e WEB_HOST=127.0.0.1 -e WEB_PORT="$DASH_PORT" -e DASHBOARD_HOST_PORT="$DASH_PORT" \
      -e NA_BROWSER__REMOTE_URL="http://127.0.0.1:$CDP_PORT" -e NA_LLM__OLLAMA__BASE_URL="${OLLAMA_URL:-http://127.0.0.1:11434}" \
      -v "$CONFIG_VOLUME":/app/config -v "$DATA_VOLUME":/data "$IMAGE" >/dev/null || die "the agent container could not be started"
  else
    "$ENGINE" run -d --name "$CONTAINER" --restart unless-stopped --stop-timeout 60 "$@" \
      -p "127.0.0.1:$DASH_PORT:8000" --add-host host.docker.internal:host-gateway \
      -e DASHBOARD_HOST_PORT="$DASH_PORT" -e NA_BROWSER__REMOTE_URL="http://host.docker.internal:$CDP_PORT" \
      -v "$CONFIG_VOLUME":/app/config -v "$DATA_VOLUME":/data "$IMAGE" >/dev/null || die "the agent container could not be started"
  fi
  i=0
  while [ $i -lt 60 ]; do dash_up "$DASH_PORT" && return 0; sleep 2; i=$((i + 1)); done
  die "The agent did not come up. See what it says with:  $ENGINE logs $CONTAINER"
}

open_dashboard() {
  tok=$(read_token); url="http://localhost:$DASH_PORT/"; [ -n "$tok" ] && url="${url}#token=$tok"
  say ""
  say "  Ready.  Dashboard: $url"
  say "  Stop it any time with:  naukri-agent stop"
  [ "$OPEN_DASH" = 1 ] || return 0
  if [ "$OS" = Darwin ]; then open "$url" >/dev/null 2>&1 || true
  elif have xdg-open; then xdg-open "$url" >/dev/null 2>&1 || true; fi
}

# ---------------------------------------------------------------- commands
cmd_start() {
  ensure_engine
  self_install "$@"
  ensure_chromium
  start_chromium
  start_container
  open_dashboard
}

cmd_stop() {
  ensure_engine
  if container_running; then
    DASH_PORT=$(state_get dash_port); tok=$(read_token)
    if [ -n "$DASH_PORT" ] && [ -n "$tok" ]; then
      say "Stopping all runs (each closes its own browser windows)..."
      curl -fs -m 70 -X POST -H "Authorization: Bearer $tok" "http://127.0.0.1:$DASH_PORT/api/v1/system/quiesce" >/dev/null 2>&1 || warn "could not ask the agent to stop its runs; stopping anyway"
    fi
  fi
  stop_chromium
  if container_exists; then say "Stopping the agent..."; "$ENGINE" stop -t 60 "$CONTAINER" >/dev/null 2>&1 || true; "$ENGINE" rm -f "$CONTAINER" >/dev/null 2>&1 || true; fi
  say "Stopped. Your data is kept. Start again with:  naukri-agent"
}

cmd_update() {
  ensure_engine
  say "Getting the newest version..."
  "$ENGINE" pull "$IMAGE" >/dev/null || die "could not download $IMAGE"
  if "$ENGINE" run --rm "$IMAGE" host-launcher > "$HOME_DIR/naukri-agent.new" 2>/dev/null && [ -s "$HOME_DIR/naukri-agent.new" ]; then
    mv "$HOME_DIR/naukri-agent.new" "$HOME_DIR/naukri-agent"; chmod +x "$HOME_DIR/naukri-agent"
  else rm -f "$HOME_DIR/naukri-agent.new"; fi
  if container_exists; then cmd_stop; fi
  cmd_start "$@"
}

cmd_status() {
  ensure_engine
  DASH_PORT=$(state_get dash_port); CDP_PORT=$(state_get cdp_port)
  if container_running && [ -n "$DASH_PORT" ] && dash_up "$DASH_PORT"; then say "Agent:     running   http://localhost:$DASH_PORT/"
  elif container_running; then say "Agent:     starting or unhealthy -> $ENGINE logs $CONTAINER"
  else say "Agent:     not running -> naukri-agent"; fi
  if [ -n "$CDP_PORT" ] && cdp_up "$CDP_PORT" && [ -n "$(chromium_pids)" ]; then say "Chromium:  running   (port $CDP_PORT)"
  else say "Chromium:  not running -> naukri-agent"; fi
  say "Engine:    $ENGINE"
}

cmd_uninstall() {
  ensure_engine
  ask_yes "Stop the agent and remove it from this computer?" || die "nothing was removed"
  cmd_stop
  if ask_yes "Also DELETE your data (users, CVs, logins, history)? This cannot be undone."; then
    "$ENGINE" volume rm -f "$DATA_VOLUME" "$CONFIG_VOLUME" >/dev/null 2>&1 || true; say "Your data was deleted."
  else say "Your data was kept (volumes $DATA_VOLUME and $CONFIG_VOLUME)."; fi
  "$ENGINE" rmi "$IMAGE" >/dev/null 2>&1 || true
  rm -f "$HOME/.local/bin/naukri-agent" "/usr/local/bin/naukri-agent" "$HOME/Desktop/Naukri Agent.command" 2>/dev/null || true
  rm -rf "$HOME_DIR/chromium" "$HOME_DIR/chromium-profile" "$HOME_DIR/tmp" "$HOME_DIR/state" "$HOME_DIR/naukri-agent"
  say "Removed."
}

CMD=start
for a in "$@"; do
  case "$a" in
    start|stop|update|status|uninstall) CMD=$a ;;
    --yes|-y) ASSUME_YES=1 ;;
    --no-open) OPEN_DASH=0 ;;
    -h|--help|help) sed -n '2,12p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "unknown option '$a' (try: naukri-agent help)" ;;
  esac
done
mkdir -p "$HOME_DIR"
"cmd_$CMD" "$@"
