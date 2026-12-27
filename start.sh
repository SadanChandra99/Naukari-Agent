#!/bin/sh
# macOS / Linux: ./start.sh  - same as start.bat (one command: install, build the UI, start, open the browser).
cd "$(dirname "$0")" || exit 1
exec "${PYTHON:-python3}" scripts/launch.py "$@"
