#!/usr/bin/env python3
"""Start one always-on agent process per enabled profile (they run in parallel). Ctrl+C stops all.

    python scripts/run_all.py                 # every enabled profile in config/config.yaml
    python scripts/run_all.py me friend       # only these
    python scripts/run_all.py --dashboard     # + dashboard at http://localhost:8080
    python scripts/run_all.py --watch         # + CV inbox watcher (drop First_Last_CV.pdf into config/resumes/inbox/)
Each process: updates the profile every 5 min, and keeps searching + applying + sharing interest in early-access roles."""
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.config import load_settings  # noqa: E402

args = [a for a in sys.argv[1:] if not a.startswith("--")]
dash = "--dashboard" in sys.argv
watch = "--watch" in sys.argv  # also run the CV inbox watcher (config/resumes/inbox/): new CV -> new user -> profile
names = args or [p.name for p in load_settings().profiles if p.enabled]
procs = [subprocess.Popen([sys.executable, "-m", "app", "--live", "--profile", n], cwd=ROOT) for n in names]
if dash:  # web UI on :8080 (DASHBOARD_PORT / DASHBOARD_TOKEN), read-only
    procs.append(subprocess.Popen([sys.executable, "-m", "app.dashboard"], cwd=ROOT))
if watch:  # onboards new CVs and starts their agents itself (dry-run until the owner sets approved: true)
    procs.append(subprocess.Popen([sys.executable, "-m", "app.onboarding", "--watch"], cwd=ROOT))
print("running:", names, "- Ctrl+C to stop")
try:
    while any(p.poll() is None for p in procs):
        time.sleep(2)
except KeyboardInterrupt:
    for p in procs:
        p.terminate()
