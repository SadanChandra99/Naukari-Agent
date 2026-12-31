"""Write the double-click launchers into share/ from the launcher sources.

    python scripts/make_share.py                      # image = docker.io/sadanchandra99/naukri-agent:latest
    python scripts/make_share.py docker.io/me/app:1.2

The share/ copies are the real launchers with the image name filled in, so they never drift: tests/test_launcher.py
fails when share/ is out of date, and re-running this script fixes it.
"""
from __future__ import annotations

import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_IMAGE = "docker.io/sadanchandra99/naukri-agent:latest"

STOP_COMMAND = """#!/bin/sh
# Double-click to stop the Naukri Agent: stops the runs, closes its Chromium, then stops the container. Your data stays.
cd "$(dirname "$0")" || exit 1
exec sh ./Naukri-Agent.command stop
"""

WINDOWS_START = """@echo off
rem Double-click to start the Naukri Agent (installs what is missing the first time).
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Naukri-Agent.ps1" %*
echo.
pause
"""

WINDOWS_STOP = """@echo off
rem Double-click to stop the Naukri Agent: stops the runs, closes its Chromium, then stops the container. Your data stays.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0Naukri-Agent.ps1" stop
echo.
pause
"""


def build(image: str = DEFAULT_IMAGE) -> dict[str, tuple[str, bool]]:
    """file name -> (content, executable)."""
    sh = (ROOT / "launcher" / "naukri-agent.sh").read_text().replace("__DEFAULT_IMAGE__", image)
    ps1 = (ROOT / "launcher" / "naukri-agent.ps1").read_text().replace("__DEFAULT_IMAGE__", image)
    return {
        "Naukri-Agent.command": (sh, True),
        "Stop-Naukri-Agent.command": (STOP_COMMAND, True),
        "Naukri-Agent.ps1": (ps1, False),
        "Naukri-Agent.bat": (WINDOWS_START.replace("\n", "\r\n"), False),
        "Stop-Naukri-Agent.bat": (WINDOWS_STOP.replace("\n", "\r\n"), False),
    }


def main(argv: list[str]) -> int:
    image = argv[1] if len(argv) > 1 else DEFAULT_IMAGE
    out = ROOT / "share"
    for name, (content, executable) in build(image).items():
        path = out / name
        path.write_bytes(content.encode())
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH if executable else mode & ~0o111)
        print("wrote", path.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
