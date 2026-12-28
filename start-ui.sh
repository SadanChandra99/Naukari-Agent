#!/bin/sh
# The web UI on this computer, for a backend that is already running (default http://127.0.0.1:8742).
cd "$(dirname "$0")" || exit 1
exec ./start.sh ui "$@"
