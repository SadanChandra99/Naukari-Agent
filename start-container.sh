#!/bin/sh
# The BACKEND in a Docker/Podman container and the web UI on this computer, signed in automatically.
cd "$(dirname "$0")" || exit 1
exec ./start.sh container "$@"
