#!/bin/sh
# Double-click to stop the Naukri Agent: stops the runs, closes its Chromium, then stops the container. Your data stays.
cd "$(dirname "$0")" || exit 1
exec sh ./Naukri-Agent.command stop
