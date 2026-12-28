"""Keeps the pre-built web UI (frontend/dist) in step with its source - automatically, nobody runs a build command.

`ensure()` is called by the launcher on every start: if the UI source changed since dist was built and Node.js is available it rebuilds,
otherwise it uses the shipped build. The access token is NEVER part of a build: the UI receives it at runtime
(from the #token= link the launcher opens), so no build can contain a secret. Standard library only.
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FE = ROOT / "frontend"
DIST = FE / "dist"
STAMP = DIST / ".source-hash"
_FILES = ("index.html", "package.json", "package-lock.json", "vite.config.ts", "tsconfig.json", "tailwind.config.js", "postcss.config.js")


def source_hash() -> str:
    """Hash of everything that goes into the build. Line endings are normalised so a Windows (CRLF) checkout hashes the same."""
    h = hashlib.sha256()
    files = sorted((FE / "src").rglob("*")) + [FE / f for f in _FILES]
    for f in files:
        if f.is_file() and ".test." not in f.name and f.name != "setupTests.ts":
            h.update(f.relative_to(FE).as_posix().encode())
            h.update(f.read_bytes().replace(b"\r\n", b"\n"))
    return h.hexdigest()


def is_current() -> bool:
    return (DIST / "index.html").exists() and STAMP.exists() and STAMP.read_text().strip() == source_hash()


def build(say=print) -> bool:  # noqa: ANN001
    npm = shutil.which("npm.cmd" if sys.platform == "win32" else "npm") or shutil.which("npm")
    if not npm:
        return False
    say("Building the web UI (one time, ~1-2 minutes)")
    for cmd in ([npm, "ci", "--no-audit", "--no-fund"], [npm, "install", "--no-audit", "--no-fund"]):
        if subprocess.call(cmd, cwd=FE) == 0:
            break
    else:
        return False
    if subprocess.call([npm, "run", "build"], cwd=FE) != 0:
        return False
    STAMP.write_text(source_hash(), encoding="utf-8")
    return True


def ensure(say=print, force: bool = False) -> str:  # noqa: ANN001
    """Returns 'current', 'built', 'shipped' (source changed but no Node.js: the shipped build is used) or 'missing'."""
    if not force and is_current():
        return "current"
    if (FE / "src").is_dir() and build(say):
        return "built"
    return "shipped" if (DIST / "index.html").exists() else "missing"


if __name__ == "__main__":
    print(ensure(force="--force" in sys.argv))
