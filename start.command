#!/bin/sh
# macOS: double-click this file in Finder (first time: right-click > Open). Same as ./start.sh, and the window stays open on errors.
cd "$(dirname "$0")" || exit 1
./start.sh "$@"
rc=$?
echo
printf 'Naukri Agent stopped (code %s). Press Enter to close this window. ' "$rc"
read -r _
exit $rc
