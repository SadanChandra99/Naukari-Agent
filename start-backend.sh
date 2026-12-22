#!/usr/bin/env bash
# Naukri Agent - BACKEND. Run this first:   ./start-backend.sh
# Does everything on first run (Python venv, packages, Chromium, config files, access token), then starts the API
# on http://127.0.0.1:8742 (or the next free port).  Options:  --host H  --port P  --help
set -euo pipefail
cd "$(dirname "$0")"

HOST="${WEB_HOST:-127.0.0.1}"; PORT_GIVEN="${WEB_PORT:+1}"; PORT="${WEB_PORT:-8742}"
while [ $# -gt 0 ]; do
  case "$1" in
    --host) HOST="$2"; shift 2;;
    --port) PORT="$2"; PORT_GIVEN=1; shift 2;;
    -h|--help) sed -n "2,4p" "$0" | sed 's/^# \{0,1\}//'; exit 0;;
    *) echo "Unknown option: $1 (try --help)"; exit 2;;
  esac
done

free_port() {  # first free TCP port >= $1 (checks up to 50)
  python3 - "$1" <<'PYEOF'
import socket, sys
p = int(sys.argv[1])
for q in range(p, p + 50):
    s = socket.socket(); s.settimeout(0.3)
    busy = s.connect_ex(("127.0.0.1", q)) == 0
    s.close()
    if not busy:
        print(q); break
PYEOF
}

c() { printf '\033[%sm%s\033[0m\n' "$1" "$2"; }
step() { c "1;34" "==> $1"; }
die() { c "1;31" "ERROR: $1"; [ $# -gt 1 ] && echo "    Fix: $2"; exit 1; }

step "Checking Python (need 3.11, 3.12 or 3.13)"
PY=""
for cand in python3.12 python3.13 python3.11 python3; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(0 if (3,11) <= sys.version_info[:2] < (3,14) else 1)' 2>/dev/null; then PY="$cand"; break; fi
done
[ -n "$PY" ] || die "Python 3.11-3.13 not found." "install it from https://www.python.org/downloads/ and run this script again"
echo "    using $($PY --version)"

step "Preparing the virtual environment (.venv)"
[ -x .venv/bin/python ] || "$PY" -m venv .venv || die "could not create .venv" "install the python venv package (Debian/Ubuntu: sudo apt install python3-venv)"
VPY=.venv/bin/python
HASH=$(cat requirements.txt | (shasum 2>/dev/null || sha1sum) | cut -d' ' -f1)
if [ "$(cat .venv/.req-hash 2>/dev/null || true)" != "$HASH" ]; then
  step "Installing Python packages (first run takes a minute)"
  "$VPY" -m pip install -q --upgrade pip
  "$VPY" -m pip install -q -r requirements.txt || die "pip install failed" "check your internet connection and re-run"
  echo "$HASH" > .venv/.req-hash
else
  echo "    packages up to date"
fi

step "Checking the Chromium browser used for Naukri"
if ! "$VPY" - <<'PYEOF' >/dev/null 2>&1
import sys
from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    import os
    sys.exit(0 if os.path.exists(p.chromium.executable_path) else 1)
PYEOF
then
  step "Installing Chromium (one time, ~150 MB)"
  "$VPY" -m playwright install chromium || die "Chromium install failed" "run: .venv/bin/python -m playwright install chromium"
else
  echo "    Chromium present"
fi

step "Creating config files if missing (never overwrites yours)"
[ -f .env ] || { cp .env.example .env; chmod 600 .env; echo "    created .env"; }
[ -f config/config.yaml ] || { cp config/config.example.yaml config/config.yaml; echo "    created config/config.yaml"; }
mkdir -p config/profiles config/resumes/inbox data

if grep -q '^LLM_PROVIDER=\|provider: ollama' .env config/config.yaml 2>/dev/null && ! command -v ollama >/dev/null 2>&1; then
  c "1;33" "Note: Ollama (free local AI for screening questions) is not installed. Questions will use your profile rules and defaults."
  echo "      To enable it: https://ollama.com/download   (or set LLM_PROVIDER=groq / gemini in .env)"
fi

FREE=$(free_port "$PORT")
if [ "$FREE" != "$PORT" ]; then
  [ -z "${PORT_GIVEN:-}" ] || die "port $PORT is already in use." "pick another: ./start-backend.sh --port <number>  (or stop the program using it)"
  c "1;33" "    port $PORT is busy, using $FREE instead"; PORT="$FREE"
fi
echo "$PORT" > .backend-port   # lets ./start-frontend.sh find this backend
step "Starting the backend"
export WEB_HOST="$HOST" WEB_PORT="$PORT"
[ -d frontend/dist ] && c "1;32" "UI (built) is also served at: http://$HOST:$PORT"
c "1;32" "Next: in another terminal run ./start-frontend.sh and open the URL it prints."
exec "$VPY" -m app.web
