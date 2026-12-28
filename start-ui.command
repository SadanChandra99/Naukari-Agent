#!/bin/sh
# macOS: double-click in Finder (first time: right-click > Open). The web UI on this computer, for a backend that is already running (default http://127.0.0.1:8742).
cd "$(dirname "$0")" || exit 1
./start.sh ui "$@"
rc=$?
echo
printf 'Stopped (code %s). Press Enter to close this window. ' "$rc"
read -r _
exit $rc
