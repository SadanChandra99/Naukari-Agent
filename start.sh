#!/bin/sh
# macOS / Linux: ./start.sh  (macOS: you can also double-click start.command).
# Needs NOTHING pre-installed: downloads a private Python 3.12 (via the small `uv` tool) into .runtime/, builds .venv, then runs
# scripts/launch.py (packages, Chromium, access token, free port, opens your browser). Later runs start in seconds.
# Modes:  ./start.sh              everything on this computer (backend + UI)
#         ./start.sh container    backend in a Docker/Podman container, UI on this computer (start-container.sh)
#         ./start.sh ui           only the UI on this computer, for a backend that already runs (start-ui.sh)
cd "$(dirname "$0")" || exit 1
MODE=app
case "${1:-}" in ui|container) MODE="$1"; shift ;; esac
ROOT=$(pwd)
RT="$ROOT/.runtime"
mkdir -p "$RT"
# everything the app installs stays in this folder; a Python from elsewhere on the machine is never used
export UV_PYTHON_INSTALL_DIR="$RT/python" UV_CACHE_DIR="$RT/uv-cache" UV_PYTHON_PREFERENCE=only-managed UV_NO_PROGRESS=1

say() { printf '==> %s\n' "$1"; }
fail() {
  printf '\nERROR: %s\n       Check your internet / VPN / proxy, then run ./start.sh again. Docker works too: docker compose up -d (docs/DOCKER.md)\n' "$1" >&2
  exit 1
}
fetch() { # url dest
  if command -v curl >/dev/null 2>&1; then curl -fsSL "$1" -o "$2"; elif command -v wget >/dev/null 2>&1; then wget -qO "$2" "$1"; else return 1; fi
}

# ---- 1. uv (one small binary) ----
UV="$RT/uv/uv"
if [ ! -x "$UV" ]; then
  if command -v uv >/dev/null 2>&1; then UV=$(command -v uv); else
    case "$(uname -s)-$(uname -m)" in
      Darwin-arm64)          T=aarch64-apple-darwin ;;
      Darwin-x86_64)         T=x86_64-apple-darwin ;;
      Linux-x86_64)          T=x86_64-unknown-linux-gnu ;;
      Linux-aarch64|Linux-arm64) T=aarch64-unknown-linux-gnu ;;
      *) fail "unsupported system $(uname -s)-$(uname -m)" ;;
    esac
    say "Downloading the Python installer tool (one time, ~20 MB)"
    URL="https://github.com/astral-sh/uv/releases/latest/download/uv-$T.tar.gz"
    rm -rf "$RT/uv-tmp"; mkdir -p "$RT/uv-tmp" "$RT/uv"
    fetch "$URL" "$RT/uv.tgz" || fail "could not download $URL"
    tar -xzf "$RT/uv.tgz" -C "$RT/uv-tmp" || fail "could not unpack the download"
    F=$(find "$RT/uv-tmp" -name uv -type f | head -n 1)
    [ -n "$F" ] || fail "uv was not in the download"
    cp "$F" "$RT/uv/uv" && chmod +x "$RT/uv/uv"
    rm -rf "$RT/uv-tmp" "$RT/uv.tgz"
    UV="$RT/uv/uv"
  fi
fi

# ---- UI-only modes: no virtual environment or packages needed (standard library only) ----
if [ "$MODE" != app ]; then
  FLAG=""; [ "$MODE" = container ] && FLAG="--container"
  NAUKRI_UV="$UV" PYTHONUTF8=1 exec "$UV" run --no-project --python 3.12 "$ROOT/scripts/ui_server.py" $FLAG "$@"
fi

# ---- 2. private Python 3.12 + virtual environment ----
VPY="$ROOT/.venv/bin/python"
if ! "$VPY" -c 'import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] < (3, 14) else 1)' >/dev/null 2>&1; then
  [ -e "$ROOT/.venv" ] && { say "Removing a broken or wrong-version .venv"; rm -rf "$ROOT/.venv"; }
  say "Setting up Python 3.12 (one time, ~30 MB)"
  "$UV" venv --seed --python 3.12 "$ROOT/.venv" || fail "could not set up Python 3.12"
fi

# ---- 3. hand over to the launcher ----
PYTHONUTF8=1 exec "$VPY" "$ROOT/scripts/launch.py" "$@"
