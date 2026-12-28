#!/bin/sh
# macOS: double-click in Finder (first time: right-click > Open). The BACKEND in a Docker/Podman container and the web UI on this computer, signed in automatically.
cd "$(dirname "$0")" || exit 1
./start.sh container "$@"
rc=$?
echo
printf 'Stopped (code %s). Press Enter to close this window. ' "$rc"
read -r _
exit $rc
