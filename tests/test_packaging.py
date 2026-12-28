"""One-click start must keep working: the UI ships pre-built (no Node.js on the user's PC) and the launchers need no preinstalled Python."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_prebuilt_ui_ships_with_the_repo() -> None:
    index = (ROOT / "frontend" / "dist" / "index.html").read_text(encoding="utf-8")
    assert "assets/" in index and list((ROOT / "frontend" / "dist" / "assets").glob("*.js"))


def test_launchers_fetch_their_own_python() -> None:
    bat = (ROOT / "start.bat").read_text(encoding="utf-8")
    assert "bootstrap.ps1" in bat and "-ExecutionPolicy Bypass" in bat and "pause" in bat
    ps1 = (ROOT / "scripts" / "bootstrap.ps1").read_text(encoding="utf-8")
    assert "only-managed" in ps1 and "venv --seed --python 3.12" in ps1 and "launch.py" in ps1
    sh = (ROOT / "start.sh").read_text(encoding="utf-8")
    assert "only-managed" in sh and "venv --seed --python 3.12" in sh and "launch.py" in sh
    assert (ROOT / "start.sh").stat().st_mode & 0o111 and (ROOT / "start.command").stat().st_mode & 0o111
    assert "\r" not in sh and "\r" not in (ROOT / "start.command").read_text(encoding="utf-8")


def test_requirements_cover_windows_needs() -> None:
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    assert "tzdata" in req and "tzlocal" in req  # Windows has no system time-zone database


def test_shipped_ui_contains_no_developer_token() -> None:
    """`npm run build` bakes VITE_API_TOKEN from frontend/.env* into the bundle; the committed UI must come from `npm run build:release`."""
    import re

    secrets = set()
    for f in (ROOT / "frontend").glob(".env*"):
        if f.name.endswith(".example"):
            continue
        secrets |= {m.group(1).strip() for m in re.finditer(r"^VITE_API_TOKEN=(.+)$", f.read_text(encoding="utf-8"), re.M) if m.group(1).strip()}
    for js in (ROOT / "frontend" / "dist").rglob("*.js"):
        text = js.read_text(encoding="utf-8")
        assert not any(s in text for s in secrets), f"{js.name} contains a dev access token: rebuild with `npm run build:release`"
