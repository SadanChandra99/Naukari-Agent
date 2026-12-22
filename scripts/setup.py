#!/usr/bin/env python3
"""One-command setup for Windows, macOS and Linux (standard library only).

    python scripts/setup.py              # interactive
    python scripts/setup.py --yes        # accept defaults (installs Ollama + model)
    python scripts/setup.py --no-ollama  # skip the local AI model (use rules only, or a Groq/Gemini key later)

Does: check Python -> create .venv -> install packages -> install Chromium -> create config.yaml/.env -> set up Ollama
(install if missing, start it, download a model that fits your RAM) -> run the config check.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIN = sys.platform == "win32"
VENV_PY = ROOT / ".venv" / ("Scripts/python.exe" if WIN else "bin/python")


def step(msg: str) -> None:
    print(f"\n=== {msg}")


def run(cmd: list[str], **kw) -> int:
    print("  $", " ".join(cmd))
    return subprocess.call(cmd, cwd=ROOT, **kw)


def ask(q: str, yes: bool) -> bool:
    if yes:
        return True
    return input(f"{q} [Y/n] ").strip().lower() in ("", "y", "yes")


def ram_gb() -> float:
    try:
        if WIN:
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("l", ctypes.c_ulong), ("m", ctypes.c_ulong), ("total", ctypes.c_ulonglong)] + \
                           [(f"x{i}", ctypes.c_ulonglong) for i in range(5)]
            ms = MS(); ms.l = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))  # type: ignore[attr-defined]
            return ms.total / 1e9
        if sys.platform == "darwin":
            return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"])) / 1e9
        return os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 1e9
    except Exception:  # noqa: BLE001
        return 8.0


def pick_model() -> str:
    gb = ram_gb()
    model = "llama3.1:8b" if gb >= 12 else "llama3.2:3b" if gb >= 6 else "llama3.2:1b"
    print(f"  RAM ~{gb:.0f} GB -> model {model}")
    return model


def setup_ollama(yes: bool, model: str) -> None:
    step("Ollama (free local AI that answers screening questions)")
    exe = shutil.which("ollama")
    if not exe:
        print("  Ollama is not installed.")
        if not ask("  Install it now?", yes):
            print("  Skipped. Install later from https://ollama.com/download and re-run this script.")
            return
        if WIN and shutil.which("winget"):
            run(["winget", "install", "-e", "--id", "Ollama.Ollama", "--accept-package-agreements", "--accept-source-agreements"])
        elif sys.platform == "darwin" and shutil.which("brew"):
            run(["brew", "install", "ollama"])
        elif sys.platform.startswith("linux"):
            run(["sh", "-c", "curl -fsSL https://ollama.com/install.sh | sh"])
        else:
            print("  Please install manually: https://ollama.com/download  (then re-run this script)")
            return
        exe = shutil.which("ollama")
        if not exe and WIN:
            cand = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/Ollama/ollama.exe"
            exe = str(cand) if cand.exists() else None
        if not exe:
            print("  Installed, but 'ollama' is not on PATH yet. Close and reopen the terminal, then re-run this script.")
            return
    print(f"  Ollama found: {exe}")
    # the agent starts `ollama serve` itself on launch (app/ai/ollama_manager.py); here we just make sure the model exists
    code = (f"from app.ai.ollama_manager import ensure_ollama; import logging, sys; logging.basicConfig(level=logging.INFO); "
            f"sys.exit(0 if ensure_ollama('http://localhost:11434', {model!r}) else 1)")
    if run([str(VENV_PY), "-c", code], env={**os.environ, "PYTHONPATH": str(ROOT)}) != 0:
        print("  Could not prepare the model automatically; run:  ollama pull " + model)
        return
    cfg = ROOT / "config" / "config.yaml"
    if cfg.exists() and "model: llama3.1:8b" in cfg.read_text() and model != "llama3.1:8b":
        cfg.write_text(cfg.read_text().replace("model: llama3.1:8b", f"model: {model}", 1))
        print(f"  config.yaml now uses {model}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--yes", action="store_true", help="accept all defaults")
    ap.add_argument("--no-ollama", action="store_true")
    a = ap.parse_args()

    step("Checking Python")
    if sys.version_info < (3, 11) or sys.version_info >= (3, 14):
        print(f"  Python {sys.version.split()[0]} found. Need 3.11, 3.12 or 3.13 (download: https://www.python.org/downloads/).")
        return 1
    print("  OK", sys.version.split()[0])

    step("Creating the virtual environment (.venv) and installing packages")
    if not VENV_PY.exists() and run([sys.executable, "-m", "venv", ".venv"]) != 0:
        return 1
    if run([str(VENV_PY), "-m", "pip", "install", "-q", "--upgrade", "pip"]) or \
            run([str(VENV_PY), "-m", "pip", "install", "-r", "requirements-dev.txt"]):
        return 1

    step("Installing the Chromium browser used for Naukri")
    if run([str(VENV_PY), "-m", "playwright", "install", "chromium"]) != 0:
        return 1

    step("Creating your config files (never overwrites existing ones)")
    for src, dst in (("config/config.example.yaml", "config/config.yaml"), (".env.example", ".env")):
        if not (ROOT / dst).exists():
            shutil.copy(ROOT / src, ROOT / dst)
            print("  created", dst)
        else:
            print("  kept existing", dst)

    if not a.no_ollama:
        setup_ollama(a.yes, pick_model())

    step("Done. Next steps")
    act = r".venv\Scripts\python" if WIN else ".venv/bin/python"
    print(f"""  1. Put your Naukri email/password in .env  (NAUKRI_EMAIL_ME / NAUKRI_PASSWORD_ME)
  2. Put your details in config/profiles/me/profile_data.yaml and your resume in config/resumes/
  3. Check:    {act} -m app --check
  4. Test run: {act} -m app --once all --dry-run --headed --force
  5. Real run: {act} -m app --once all --live --force
  Full guide: README.md ("Beginner guide")""")
    return 0


if __name__ == "__main__":
    sys.exit(main())
