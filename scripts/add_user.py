#!/usr/bin/env python3
"""Add a user from their resume: creates config/profiles/<Name_From_CV>/ with the resume + a profile_data.yaml to fill in.

    python scripts/add_user.py ~/Downloads/Jane_Doe_CV.pdf
    python scripts/add_user.py cv.docx --name Jane_Doe        # override the detected name
    python scripts/add_user.py cv.pdf --email jane@x.com --password 'secret'   # writes the folder's private .env
The folder name is the user name (`--profile Jane_Doe`). Run `python scripts/run_all.py` to start every user.
"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROFILES = ROOT / "config" / "profiles"
sys.path.insert(0, str(ROOT))
from app.onboarding.cv_extract import name_from_filename, name_from_text, read_cv_text, slug  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("resume")
    ap.add_argument("--name", help="folder/user name (default: detected from the CV)")
    ap.add_argument("--email", help="Naukri login email -> <folder>/.env")
    ap.add_argument("--password", help="Naukri password -> <folder>/.env")
    a = ap.parse_args()
    src = Path(a.resume).expanduser()
    if not src.is_file() or src.suffix.lower() not in (".pdf", ".docx", ".doc"):
        print("Give a .pdf / .docx / .doc resume file.")
        return 1
    try:
        text_name = name_from_text(read_cv_text(src))
    except Exception:  # noqa: BLE001
        text_name = ""
    person = a.name or text_name or name_from_filename(src)
    user = slug(person)
    if not user:
        print("Could not work out a name; pass --name.")
        return 1
    dest = PROFILES / user
    if dest.exists():
        print(f"{dest} already exists - nothing changed (delete it or use --name).")
        return 1
    dest.mkdir(parents=True)
    shutil.copy(src, dest / f"resume{src.suffix.lower()}")
    tpl = (PROFILES / "_template" / "profile_data.yaml").read_text(encoding="utf-8")
    (dest / "profile_data.yaml").write_text(tpl.replace("name: Your Name", f"name: {person}", 1), encoding="utf-8")
    env = f"NAUKRI_EMAIL={a.email or ''}\nNAUKRI_PASSWORD={a.password or ''}\n"
    (dest / ".env").write_text(env, encoding="utf-8")
    (dest / ".env").chmod(0o600)
    print(f"Created {dest.relative_to(ROOT)}/\n  resume{src.suffix.lower()}, profile_data.yaml (fill in truthfully), .env (Naukri login)")
    print(f"Next: edit those files, then  python -m app --check --profile {user}  and  python scripts/run_all.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
