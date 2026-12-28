#!/usr/bin/env bash
# Naukri Agent - FRONTEND (the web UI). Run after ./start-backend.sh:   ./start-frontend.sh
# Installs UI packages on first run and starts the UI on http://localhost:5742 (or the next free port).
# Options:  --build   build the UI once; the backend then serves it itself on its own port
#           --port P  --help
set -euo pipefail
cd "$(dirname "$0")"

PORT=5742; PORT_GIVEN=; BUILD=0
while [ $# -gt 0 ]; do
  case "$1" in
    --build) BUILD=1; shift;;
    --port) PORT="$2"; PORT_GIVEN=1; shift 2;;
    -h|--help) sed -n "2,5p" "$0" | sed 's/^# \{0,1\}//'; exit 0;;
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

step "Checking Node.js (need 18 or newer)"
command -v node >/dev/null 2>&1 || die "Node.js not found." "install it from https://nodejs.org (LTS) and run this script again"
NODE_MAJOR=$(node -p 'process.versions.node.split(".")[0]')
[ "$NODE_MAJOR" -ge 18 ] || die "Node $(node -v) is too old." "install Node 18+ from https://nodejs.org"
echo "    node $(node -v)"

cd frontend
STAMP=node_modules/.install-stamp
if [ ! -d node_modules ] || [ package.json -nt "$STAMP" ] || [ ! -f "$STAMP" ]; then
  step "Installing UI packages (first run takes a minute)"
  npm install --no-audit --no-fund || die "npm install failed" "check your internet connection and re-run"
  touch "$STAMP"
else
  echo "    packages up to date"
fi

# The UI needs the access token the backend uses. Reuse the one in ../.env, or create it (the backend will keep it).
if [ ! -f ../.env ]; then [ -f ../.env.example ] && cp ../.env.example ../.env && chmod 600 ../.env || touch ../.env; fi
if ! grep -q '^API_TOKEN=.' ../.env; then
  TOKEN=$( (python3 -c 'import secrets; print(secrets.token_urlsafe(24))' 2>/dev/null) || openssl rand -base64 24 | tr -d '=+/' )
  printf '\nAPI_TOKEN=%s\n' "$TOKEN" >> ../.env
fi
TOKEN=$(grep '^API_TOKEN=' ../.env | tail -1 | cut -d= -f2-)
rm -f .env.local   # older versions wrote the token here and Vite copied it into builds; the token is now passed at runtime in the #token= link

if [ "$BUILD" = 1 ]; then
  step "Building the UI"
  npm run build || die "build failed"
  c "1;32" "Built. Restart ./start-backend.sh and open the UI URL it prints  (access token is in .env as API_TOKEN)"
  exit 0
fi

BP=$(cat ../.backend-port 2>/dev/null || echo 8742)
if ! curl -fsS -m 2 "http://127.0.0.1:$BP/api/v1/health" >/dev/null 2>&1; then
  c "1;33" "The backend is not running yet. Start it in another terminal:  ./start-backend.sh"
fi
FREE=$(free_port "$PORT")
if [ "$FREE" != "$PORT" ]; then
  [ -z "$PORT_GIVEN" ] || die "port $PORT is already in use." "pick another: ./start-frontend.sh --port <number>"
  c "1;33" "    port $PORT is busy, using $FREE instead"; PORT="$FREE"
fi
export VITE_BACKEND="http://127.0.0.1:$BP"   # the dev server proxies /api to the backend
echo "    talking to the backend at $VITE_BACKEND"
step "Starting the UI"
c "1;32" "Open  http://localhost:$PORT/#token=$TOKEN   (the link signs you in; the token is also in .env as API_TOKEN)"
( sleep 4; { command -v open >/dev/null 2>&1 && open "http://localhost:$PORT/#token=$TOKEN"; } || { command -v xdg-open >/dev/null 2>&1 && xdg-open "http://localhost:$PORT/#token=$TOKEN"; } ) >/dev/null 2>&1 &
exec npm run dev -- --host 127.0.0.1 --port "$PORT" --strictPort
