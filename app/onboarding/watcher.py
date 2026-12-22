"""Inbox watcher + onboarding pipeline.

    python -m app.onboarding --watch            # keep watching config/resumes/inbox/
    python -m app.onboarding --once             # process whatever is in the inbox now, then exit
    python -m app.onboarding --once --no-naukri # only extract + write the user folder (no browser)

Per file:  stable? -> not seen before (sha256)? -> name -> user folder -> CV extraction -> profile_data.yaml
           -> credentials? -> Naukri login/registration + fill empty sections -> awaiting_approval (dry-run)
Originals are moved (never deleted) to the processed folder. One user's failure never affects another.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import logging
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from app.ai.provider import LLMProvider, build_provider
from app.config import Settings, load_settings
from app.db.repository import Repository
from app.errors import AgentError, ChallengeRequired, ConfigError
from app.logging_setup import register_secret, setup_logging
from app.notify import Notifier
from app.onboarding.cv_extract import Extraction, extract_cv, name_from_filename, slug, to_profile_yaml
from app.onboarding.state import OnboardingState

log = logging.getLogger("app.onboarding")
EXTS = {".pdf", ".docx"}
ROOT = Path(__file__).resolve().parents[2]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class Onboarder:
    def __init__(self, settings: Settings, llm: LLMProvider | None, notifier: Notifier, naukri: bool = True) -> None:
        self.s, self.llm, self.notifier, self.use_naukri = settings, llm, notifier, naukri
        self.cfg = settings.onboarding
        self.inbox, self.done_dir = Path(self.cfg.inbox_dir), Path(self.cfg.processed_dir)
        self.seen_path = Path(settings.storage.data_dir) / "processed_resumes.json"
        self.pending: dict[Path, tuple[int, float, float]] = {}  # path -> (size, mtime, first_seen_stable_at)
        self.children: dict[str, subprocess.Popen] = {}
        self.inbox.mkdir(parents=True, exist_ok=True)

    # ---- inbox -------------------------------------------------------------- #
    def _seen(self) -> dict[str, str]:
        return json.loads(self.seen_path.read_text()) if self.seen_path.exists() else {}

    def _mark_seen(self, digest: str, user: str) -> None:
        self.seen_path.parent.mkdir(parents=True, exist_ok=True)
        seen = self._seen()
        seen[digest] = user
        self.seen_path.write_text(json.dumps(seen, indent=1))

    def ready_files(self, immediate: bool = False) -> list[Path]:
        """Files whose size+mtime have not changed for `stable_seconds` (so a copy/upload in progress is skipped)."""
        now, ready = time.monotonic(), []
        current = {p for p in self.inbox.iterdir() if p.is_file() and p.suffix.lower() in EXTS and not p.name.startswith((".", "~$"))}
        for gone in set(self.pending) - current:
            del self.pending[gone]
        for p in sorted(current):
            st = p.stat()
            sig = (st.st_size, st.st_mtime)
            prev = self.pending.get(p)
            if prev is None or prev[:2] != sig:
                self.pending[p] = (*sig, now)
                if immediate and time.time() - st.st_mtime >= self.cfg.stable_seconds:
                    ready.append(p)
                continue
            if now - prev[2] >= self.cfg.stable_seconds:
                ready.append(p)
        return ready

    # ---- one CV --------------------------------------------------------------- #
    async def process(self, path: Path) -> dict[str, Any]:
        digest = sha256(path)
        report: dict[str, Any] = {"file": path.name, "resume_hash": digest, "user": None, "state": "new", "errors": []}
        if digest in self._seen():
            log.info("skip %s: already processed for user %s", path.name, self._seen()[digest])
            self._archive(path, "duplicates")
            report["state"] = "duplicate"
            return report
        user = ""
        try:
            ext: Extraction = await extract_cv(path, self.llm if self.cfg.use_llm else None)
            cv = ext.data
            person = cv["name"] or name_from_filename(path)
            user = slug(person)
            if not user:
                raise AgentError("could not determine a user name from the CV or file name; rename the file First_Last_CV.pdf")
            report["user"] = user
            fn = slug(name_from_filename(path))
            if fn and cv["name"] and fn.lower() != user.lower():
                report["errors"].append(f"name mismatch: file says '{fn}', CV says '{user}' (using the CV)")
            folder = Path(self.s.profiles_dir) / user
            existing = folder.exists()
            folder.mkdir(parents=True, exist_ok=True)
            state = OnboardingState(folder)
            self._install_files(path, folder, cv, existing, ext)
            report["extraction"] = {"fields_filled": sum(1 for k in ("name", "email", "phone", "location", "current_company") if cv.get(k))
                                    + len(cv["skills"]) + len(cv["experience"]) + len(cv["education"]),
                                    "low_confidence": ext.low_confidence, "needs_user_input": ext.needs_user_input,
                                    "llm_used": bool(cv.get("llm_used"))}
            state.set("extracted", resume_hash=digest, source_file=path.name)
            (folder / "extraction_report.json").write_text(json.dumps(
                {k: v for k, v in cv.items() if k != "experience"} | {"experience": [{k: v for k, v in r.items() if not k.startswith("_") and k != "body"} for r in cv["experience"]]},
                indent=2, default=str), encoding="utf-8")
            self._mark_seen(digest, user)
            if self.use_naukri and self.cfg.naukri_login:
                await self._naukri(user, cv, state, report)
            else:
                report["state"] = state.state
            await self.notifier.notify("apply_summary", f"CV onboarded: {user} ({report['state']})", self._summary(report))
            self._archive(path, "")
        except Exception as e:  # noqa: BLE001 - isolation: never let one CV stop the watcher
            log.exception("onboarding failed for %s", path.name)
            report["state"], report["errors"] = "error", [*report["errors"], f"{type(e).__name__}: {e}"]
            if user and (Path(self.s.profiles_dir) / user).exists():
                OnboardingState(Path(self.s.profiles_dir) / user).set("error", note=str(e)[:200])
            await self.notifier.notify("error", f"CV onboarding failed: {path.name}", str(e))
        return report

    def _install_files(self, src: Path, folder: Path, cv: dict[str, Any], existing: bool, ext: Extraction) -> None:
        resume = folder / f"resume{src.suffix.lower()}"
        for old in folder.glob("resume.*"):  # keep previous resumes as resume.<timestamp>.bak<ext>; never delete
            if old.suffix.lower() in EXTS:
                old.rename(folder / f"resume.{datetime.now():%Y%m%d%H%M%S}.bak{old.suffix.lower()}")
        shutil.copy2(src, resume)
        yaml_text = to_profile_yaml(cv)
        target = folder / "profile_data.yaml"
        if existing and target.exists():  # RESUME UPDATE: never clobber hand-edited data
            (folder / "profile_data.proposed.yaml").write_text(yaml_text, encoding="utf-8")
            log.info("%s exists: wrote profile_data.proposed.yaml (diff it against profile_data.yaml)", target)
        else:
            target.write_text(yaml_text, encoding="utf-8")
        if not (folder / ".env").exists():
            (folder / ".env").write_text("NAUKRI_EMAIL=\nNAUKRI_PASSWORD=\n", encoding="utf-8")
            (folder / ".env").chmod(0o600)
        ov = folder / "overrides.yaml"
        if not ov.exists():  # new users: search Hyderabad first; dry-run until approved (unless auto_approve)
            tot = cv.get("total_experience_years") or 0
            kws = list(dict.fromkeys([r["title"] for r in cv["experience"] if r.get("title")][:3]
                                     + [f"{cv['skills'][0]['name']} Developer"] * bool(cv["skills"])))
            search = {"locations": self.cfg.search_locations, "experience_min": max(0, int(tot) - 1), "experience_max": int(tot) + 3}
            if kws:
                search["keywords"] = kws
            ov.write_text(("# approved: false = dry-run only (nothing is submitted). Flip to true to start applying.\n" if not self.cfg.auto_approve else "")
                          + yaml.safe_dump({"approved": bool(self.cfg.auto_approve), "search": search}, sort_keys=False), encoding="utf-8")

    async def _naukri(self, user: str, cv: dict[str, Any], state: OnboardingState, report: dict[str, Any]) -> None:
        from app.naukri.onboard import NaukriOnboarder
        from app.naukri.profile_updater import ProfileUpdater

        fresh = load_settings(self.s.config_path or None)  # picks up the new folder
        profile = fresh.get_profile(user)
        try:
            email, password = fresh.credentials(profile)
            register_secret(password)
        except ConfigError:
            state.set("awaiting_credentials", note="fill NAUKRI_EMAIL / NAUKRI_PASSWORD in the user's .env")
            report["state"] = "awaiting_credentials"
            await self.notifier.notify("error", f"{user} needs Naukri credentials", f"Fill {profile.folder}/.env and re-run.")
            return
        data = fresh.load_profile_data(profile)
        try:
            repo = Repository(fresh.storage.db_path, fresh.schedule.timezone)
            try:
                res = await NaukriOnboarder(fresh, ProfileUpdater(fresh, repo), self.notifier).run(profile, data, cv)
            finally:
                repo.close()
        except ChallengeRequired as e:
            state.set("challenge", note=str(e)[:200])
            report.update(state="challenge", checkpoints_hit=["otp/captcha/login"])
            report["errors"].append(str(e))
            return
        state.set("logged_in")
        if self.cfg.populate_profile:
            state.set("profile_populated")
        report["profile"] = res
        state.set("awaiting_approval", sections=res)
        report["state"] = "awaiting_approval"
        report["applications"] = {"dry_run": not self.cfg.auto_approve}
        if self.cfg.spawn_agents:
            self.spawn(user)

    def spawn(self, user: str) -> None:
        if user in self.children and self.children[user].poll() is None:
            return
        self.children[user] = subprocess.Popen([sys.executable, "-m", "app", "--live", "--profile", user], cwd=ROOT)
        log.info("agent started for %s (pid %s); applications stay dry-run until approved", user, self.children[user].pid)

    @staticmethod
    def _summary(r: dict[str, Any]) -> str:
        ex = r.get("extraction", {})
        return (f"state={r['state']}  needs_user_input={ex.get('needs_user_input')}  low_confidence={ex.get('low_confidence')}\n"
                f"profile={r.get('profile')}\nerrors={r['errors']}\n"
                "CTC/notice/relocation use defaults unless set: python scripts/set_answers.py <user>. Set approved: true in overrides.yaml to start applying.")

    def _archive(self, path: Path, sub: str) -> None:
        dest = self.done_dir / sub if sub else self.done_dir
        dest.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(dest / f"{datetime.now():%Y%m%d%H%M%S}_{path.name}"))

    # ---- loops ----------------------------------------------------------------- #
    async def run_once(self) -> list[dict[str, Any]]:
        return [await self.process(p) for p in self.ready_files(immediate=True)]

    async def watch(self) -> None:
        log.info("watching %s every %ss (Ctrl+C to stop)", self.inbox, self.cfg.poll_seconds)
        while True:
            for p in self.ready_files():
                rep = await self.process(p)
                print(json.dumps(rep, indent=2, default=str))
            await asyncio.sleep(self.cfg.poll_seconds)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.onboarding", description="CV inbox -> Naukri profile -> applications")
    ap.add_argument("--config")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--watch", action="store_true")
    g.add_argument("--once", action="store_true")
    ap.add_argument("--no-naukri", action="store_true", help="only extract and write the user folder")
    ap.add_argument("--headed", action="store_true")
    a = ap.parse_args(argv)

    async def go() -> int:
        s = load_settings(a.config)
        if a.headed:
            s.browser.headless = False
        setup_logging(s.storage)
        llm = None
        if s.onboarding.use_llm and s.llm.provider != "none":
            if s.llm.provider == "ollama" or "ollama" in s.llm.fallback_chain:
                from app.ai.ollama_manager import ensure_ollama
                await asyncio.to_thread(ensure_ollama, s.llm.ollama.base_url, s.llm.ollama.model)
            llm = build_provider(s.llm)
        ob = Onboarder(s, llm, Notifier(s.notify), naukri=not a.no_naukri)
        try:
            if a.once:
                reps = await ob.run_once()
                print(json.dumps(reps, indent=2, default=str) if reps else f"nothing to process in {ob.inbox}")
                return 0 if all(r["state"] != "error" for r in reps) else 1
            await ob.watch()
            return 0
        finally:
            for c in ob.children.values():
                c.terminate()
            if llm:
                await llm.aclose()

    try:
        return asyncio.run(go())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
