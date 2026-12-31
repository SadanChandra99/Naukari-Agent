#!/bin/sh
# Container entrypoint. Lets PaaS platforms without file mounts (Render, Railway, Fly, Cloud Run...) receive
# non-secret config files as base64 env vars:
#   CONFIG_YAML_B64            -> /app/config/config.yaml
#   PROFILE_DATA_B64_<NAME>    -> /app/config/profiles/<name>/profile_data.yaml   (name lower-cased)
#   RESUME_B64_<NAME>          -> /app/config/resumes/<name>.pdf
# Generate:  base64 -w0 config/config.yaml   (macOS: base64 -i config/config.yaml)
set -e

# The image carries the small program that end users run on THEIR computer (it starts Chromium + this container). It prints itself:
#   docker run --rm <image> host-launcher | sh              (macOS / Linux)
#   docker run --rm <image> host-launcher-ps1 | Out-String | iex         (Windows PowerShell)
case "${1:-}" in
  host-launcher)     exec sed "s|__DEFAULT_IMAGE__|${NAUKRI_IMAGE_NAME:-naukri-agent:latest}|" /app/launcher/naukri-agent.sh ;;
  host-launcher-ps1) exec sed "s|__DEFAULT_IMAGE__|${NAUKRI_IMAGE_NAME:-naukri-agent:latest}|" /app/launcher/naukri-agent.ps1 ;;
esac

decode() { printf '%s' "$1" | base64 -d; }

# ---- first start: everything the app needs is created here, so `docker run` / `docker compose up` works with ZERO setup -------------------
mkdir -p /app/config/profiles /app/config/resumes/inbox /data
# No config file is needed: the app starts with built-in defaults and no users. Users are created in the web UI (config/profiles/<user>/),
# machine settings are saved from the UI's Settings page into /data/app_settings.json.
# the access token for the web UI: yours (API_TOKEN) or one generated once and kept in the data volume
if [ -z "${API_TOKEN:-}" ]; then
  if [ ! -s /data/api_token ]; then
    python -c 'import secrets; print(secrets.token_urlsafe(24))' > /data/api_token
    chmod 600 /data/api_token 2>/dev/null || true
  fi
  API_TOKEN=$(cat /data/api_token); export API_TOKEN
fi
echo
echo "================================================================"
echo "  Naukri Agent is starting"
echo "  Open:          http://localhost:${DASHBOARD_HOST_PORT:-8742}"
echo "  Access token:  $API_TOKEN"
echo "  Signed-in link: http://localhost:${DASHBOARD_HOST_PORT:-8742}/#token=$API_TOKEN"
if [ "${VNC:-0}" = "1" ]; then echo "  Live browser:  http://localhost:${VNC_HOST_PORT:-6080}/vnc.html?autoconnect=1&resize=scale"; fi
echo "================================================================"
echo

if [ -n "${CONFIG_YAML_B64:-}" ]; then
  mkdir -p /app/config
  decode "$CONFIG_YAML_B64" > /app/config/config.yaml
fi

env | grep -o '^PROFILE_DATA_B64_[A-Za-z0-9_]*' | while read -r var; do
  name=$(printf '%s' "${var#PROFILE_DATA_B64_}" | tr 'A-Z' 'a-z')
  mkdir -p "/app/config/profiles/$name"
  eval "val=\${$var}"
  decode "$val" > "/app/config/profiles/$name/profile_data.yaml"
done

env | grep -o '^RESUME_B64_[A-Za-z0-9_]*' | while read -r var; do
  name=$(printf '%s' "${var#RESUME_B64_}" | tr 'A-Z' 'a-z')
  mkdir -p /app/config/resumes
  eval "val=\${$var}"
  decode "$val" > "/app/config/resumes/$name.pdf"
done

# Optional live view of the browser: VNC=1 starts a virtual screen (Xvfb) + x11vnc + noVNC (web viewer on :6080).
if [ "${VNC:-0}" = "1" ]; then
  export DISPLAY="${DISPLAY:-:99}"
  rm -f /tmp/.X99-lock
  Xvfb "$DISPLAY" -screen 0 "${VNC_RESOLUTION:-1600x900x24}" -nolisten tcp >/tmp/xvfb.log 2>&1 &
  sleep 1
  if [ -n "${VNC_PASSWORD:-}" ]; then
    x11vnc -storepasswd "$VNC_PASSWORD" /tmp/vncpass >/dev/null 2>&1
    x11vnc -display "$DISPLAY" -forever -shared -rfbport 5900 -rfbauth /tmp/vncpass -noxdamage >/tmp/x11vnc.log 2>&1 &
  else
    x11vnc -display "$DISPLAY" -forever -shared -rfbport 5900 -nopw -noxdamage >/tmp/x11vnc.log 2>&1 &
  fi
  websockify --web /usr/share/novnc 6080 localhost:5900 >/tmp/novnc.log 2>&1 &
  echo "live browser view: http://localhost:6080/vnc.html?autoconnect=1&resize=scale"
fi

exec "$@"
