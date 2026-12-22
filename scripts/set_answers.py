#!/usr/bin/env python3
"""Fill the owner-only facts a CV can't contain into a profile's profile_data.yaml (comments are preserved).

    python scripts/set_answers.py Jane_Doe                       # asks for anything still missing
    python scripts/set_answers.py Jane_Doe --current-ctc 12 --expected-ctc 18 --notice-days 30 --relocate yes
Defaults when unset: current CTC 15 LPA, expected = current, immediate joiner, willing to relocate.
Once saved, the agent answers these automatically whenever Naukri (or a company form) asks about CTC, notice period,
joining time, relocation or serving notice. Remove any remaining TODO(user) lines and set approved: true to go live.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.profile_store import set_field  # noqa: E402


def yes(v: str) -> bool:
    return v.strip().lower() in ("y", "yes", "true", "1")


def ask(prompt: str, cast, current):
    while True:
        raw = input(f"{prompt} [{'unset' if current in (None, 0, '') else current}]: ").strip()
        if raw == "":
            return None
        try:
            return cast(raw)
        except ValueError:
            print("  please enter a number" if cast is not str else "  invalid")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("profile", help="folder name under config/profiles/")
    ap.add_argument("--current-ctc", type=float, help="LPA")
    ap.add_argument("--expected-ctc", type=float, help="LPA")
    ap.add_argument("--notice-days", type=int, help="0 = immediate joiner")
    ap.add_argument("--serving-notice", choices=["yes", "no"])
    ap.add_argument("--relocate", choices=["yes", "no"])
    ap.add_argument("--preferred-locations", help="comma separated, e.g. 'Hyderabad,Pune'")
    a = ap.parse_args()
    path = ROOT / "config" / "profiles" / a.profile / "profile_data.yaml"
    if not path.exists():
        print(f"not found: {path}")
        return 1
    text = path.read_text(encoding="utf-8")
    cur = yaml.safe_load(text) or {}
    vals = {"current_ctc_lpa": a.current_ctc, "expected_ctc_lpa": a.expected_ctc, "notice_period_days": a.notice_days,
            "serving_notice": None if a.serving_notice is None else a.serving_notice == "yes",
            "willing_to_relocate": None if a.relocate is None else a.relocate == "yes"}
    if sys.stdin.isatty() and not any(v is not None for v in vals.values()) and not a.preferred_locations:
        vals["current_ctc_lpa"] = ask("Current CTC (LPA)", float, cur.get("current_ctc_lpa"))
        vals["expected_ctc_lpa"] = ask("Expected CTC (LPA)", float, cur.get("expected_ctc_lpa"))
        vals["notice_period_days"] = ask("Notice period (days, 0 = immediate)", int, cur.get("notice_period_days"))
        s = ask("Currently serving notice? (y/n)", str, cur.get("serving_notice"))
        vals["serving_notice"] = None if s is None else yes(s)
        r = ask("Willing to relocate? (y/n)", str, cur.get("willing_to_relocate"))
        vals["willing_to_relocate"] = None if r is None else yes(r)
        a.preferred_locations = ask("Preferred locations (comma separated)", str, ", ".join(cur.get("preferred_locations") or []))
    for k, v in vals.items():
        if v is not None:
            text = set_field(text, k, v)
    if a.preferred_locations:
        locs = [x.strip() for x in a.preferred_locations.split(",") if x.strip()]
        text = set_field(text, "preferred_locations", locs)
    # a value the owner just supplied is no longer a TODO
    for k in [k for k, v in vals.items() if v is not None] + (["preferred_locations"] if a.preferred_locations else []):
        text = re.sub(rf"^({re.escape(k)}:.*?)\s*#\s*TODO\(user\).*$", r"\1", text, flags=re.M)
    path.write_text(text, encoding="utf-8")
    from app.config import ProfileData
    data = ProfileData(**yaml.safe_load(text))
    left = data.defaulted_fields()
    todo = text.count("TODO(user)")
    print(f"saved {path.relative_to(ROOT)}")
    print("defaults still in use for: " + ", ".join(left) if left else "all owner-only answers are set explicitly")
    if todo:
        print(f"{todo} TODO(user) comment(s) remain (review them; the agent stays in dry-run until they are gone).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
