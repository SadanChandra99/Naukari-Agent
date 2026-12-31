#!/bin/sh
# macOS: double-click (first time: right-click > Open). Starts the separate Chromium window (blue icon) the agent drives. Leave it open.
# Only open-source Chromium is used, never Google Chrome. Logins for the agent are kept in ~/.naukri-agent-chromium.
PORT="${NAUKRI_BROWSER_PORT:-9222}"
PROFILE="${NAUKRI_CHROMIUM_PROFILE:-$HOME/.naukri-agent-chromium}"

if curl -s -m 2 "http://localhost:$PORT/json/version" >/dev/null 2>&1; then
  echo "Chromium is already running for the agent (port $PORT). Nothing to do."; exit 0
fi

APP=""
for a in "/Applications/Chromium.app" "$HOME/Applications/Chromium.app"; do [ -d "$a" ] && APP="$a" && break; done
if [ -z "$APP" ]; then   # Chromium that Playwright downloaded (also the blue Chromium icon)
  for a in "$HOME"/Library/Caches/ms-playwright/chromium-*/chrome-mac*/Chromium.app; do [ -d "$a" ] && APP="$a"; done
fi
if [ -z "$APP" ]; then
  echo "Chromium was not found on this Mac."
  echo "Install it once (needs Homebrew):"
  echo "    brew install --cask chromium"
  echo "    xattr -cr /Applications/Chromium.app      # lets macOS open this unsigned build"
  echo "or download it from https://download-chromium.appspot.com/ and drag Chromium.app into Applications."
  echo "Then run this file again."; exit 1
fi

echo "Starting Chromium: $APP"
open -na "$APP" --args --remote-debugging-port=$PORT --enable-automation --user-data-dir="$PROFILE" --no-first-run --no-default-browser-check
printf "Waiting for it to be ready (the first start can take up to a minute)"
for i in $(seq 1 60); do
  if curl -s -m 2 "http://localhost:$PORT/json/version" >/dev/null 2>&1; then echo; echo "Ready. Leave Chromium open and start the agent."; exit 0; fi
  printf "."; sleep 2
done
echo; echo "Chromium did not answer on port $PORT. Quit it completely (Cmd+Q) and run this file again."; exit 1
