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


def test_no_build_can_contain_a_token() -> None:
    """The UI gets its access token at runtime (#token= link), never from a build-time variable, so a build can never leak one."""
    import re

    for f in [*(ROOT / "frontend" / "src").rglob("*.ts*"), *(ROOT / "scripts").glob("*"), ROOT / "start-frontend.sh", ROOT / "frontend" / "package.json"]:
        if f.is_file() and f.name != "test_packaging.py":
            assert "VITE_API_TOKEN" not in f.read_text(encoding="utf-8", errors="ignore").replace("rm -f .env.local", ""), f"{f} reads a build-time token"
    secrets = set()
    for f in (ROOT / ".env", ROOT / "data" / "api_token"):
        if f.is_file():
            secrets |= {m.strip() for m in re.findall(r"^API_TOKEN=(.+)$", f.read_text(encoding="utf-8"), re.M)} | ({f.read_text().strip()} if f.name == "api_token" else set())
    for js in (ROOT / "frontend" / "dist").rglob("*.js"):
        text = js.read_text(encoding="utf-8")
        assert not any(t and len(t) > 8 and t in text for t in secrets), f"{js.name} contains an access token"


def test_shipped_ui_matches_its_source() -> None:
    """If this fails, frontend/src changed without rebuilding frontend/dist: run start.sh / start.bat once (it rebuilds by itself) and commit."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_ui", ROOT / "scripts" / "build_ui.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.is_current(), "frontend/dist is out of date with frontend/src"
