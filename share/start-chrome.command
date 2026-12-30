#!/bin/sh
# macOS: double-click (first time: right-click > Open). Starts the separate Chrome window the agent drives. Leave it open.
# Your normal Chrome is untouched; logins for the agent are kept in ~/.naukri-agent-chrome.
open -na "Google Chrome" --args --remote-debugging-port=9222 --enable-automation --user-data-dir="$HOME/.naukri-agent-chrome"
