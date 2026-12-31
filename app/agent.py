"""Orchestrator: wires login -> profile update / job search / job apply for one profile."""
from __future__ import annotations

import asyncio
import contextvars
import logging
import random
import time
from pathlib import Path
from dataclasses import dataclass
from typing import Literal

from playwright.async_api import Error as PlaywrightError

from app.ai.matcher import Matcher
from app.ai.provider import LLMProvider
from app.ai.qa_agent import QAAgent
from app.context import load_context
from app.config import ProfileCfg, ProfileData, SearchCfg, Settings
from app.db import models as m
from app.db.repository import Repository
from app.errors import BlockedError, BrowserUnavailable, ChallengeRequired, CircuitOpen, ConfigError, PageLoadError
from app.jobs import JobPosting
from app.linkedin.runner import LinkedInRunner
from app.linkedin.session import LinkedInSession
from app.linkedin.session import ensure_login as li_login
from app.naukri.browser import NaukriSession, is_browser_fault, set_stage
from app.runtime.activity import TRACKER
from app.naukri.job_apply import JobApplier
from app.naukri.job_search import JobSearcher
from app.naukri.login import ensure_login
from app.naukri.profile_updater import ProfileUpdater
from app.notify import Notifier
from app.safety import CircuitBreaker
from app.util import retry_async

log = logging.getLogger(__name__)
Kind = Literal["update", "search", "apply", "cycle", "all", "visibility", "linkedin", "both"]  # linkedin = LinkedIn search+apply; both = Naukri cycle + LinkedIn  # cycle = search+apply loop, no profile update


APPLYING = ("cycle", "both", "apply")  # run kinds that apply to jobs: the profile is refreshed first when due


@dataclass
class RunOutcome:
    ok: bool
    detail: str


class Agent:
    def __init__(self, settings: Settings, repo: Repository, notifier: Notifier, llm: LLMProvider) -> None:
        self.s, self.repo, self.notifier, self.llm = settings, repo, notifier, llm
        self._applied_var: contextvars.ContextVar[int] = contextvars.ContextVar("applied", default=0)  # per run, never shared
        self._breakers: dict[str, CircuitBreaker] = {}
        self._applier_var: contextvars.ContextVar[JobApplier | None] = contextvars.ContextVar("applier", default=None)
        self.context = load_context(settings.context_file, settings.context_max_chars)
        self.matcher = Matcher(llm, self.context.llm_brief)
        self.qa = QAAgent(settings.qa, repo, llm, self.context.llm_brief)
        self.linkedin = LinkedInRunner(settings, repo, self.matcher, self.qa, notifier)
        self.updater = ProfileUpdater(settings, repo)
        self.searcher = JobSearcher(settings.browser)
        self.applier = JobApplier(settings.browser, settings.qa, self.qa, notifier, settings.browser.headless)

    def breaker_for(self, profile: str) -> CircuitBreaker:
        if profile not in self._breakers:
            self._breakers[profile] = CircuitBreaker(self.repo, self.s.safety, scope=profile)
        return self._breakers[profile]

    def set_llm(self, llm: LLMProvider) -> None:
        """Swap the AI everywhere it is used. Matching, screening answers, the company-site agent and the mailbox reader all read
        `matcher.llm` / `qa.llm`, so replacing only `self.llm` would leave them calling the old (closed) provider."""
        self.llm = self.matcher.llm = self.qa.llm = llm

    def _new_applier(self) -> JobApplier:
        """JobApplier keeps per-apply state (resume path, person name), so every run gets its own instance."""
        return JobApplier(self.s.browser, self.s.qa, self.qa, self.notifier, self.s.browser.headless)

    # ---- public entrypoint: never raises ------------------------------------ #
    async def run(self, kind: Kind, profile_name: str) -> RunOutcome:
        pname = profile_name
        breaker = self.breaker_for(pname + (":linkedin" if kind == "linkedin" else ""))  # LinkedIn blocks never pause Naukri (and vice versa)
        self._applier_var.set(self._new_applier())  # task-local: parallel runs never share applier state
        try:
            if breaker.is_open():
                raise CircuitOpen(f"circuit breaker open for another {breaker.remaining_hours():.1f}h")
            profile = self.s.get_profile(profile_name)
            detail = await retry_async(
                lambda: self._run_once(kind, profile),
                retries=min(2, self.s.safety.max_retries), base=self.s.safety.backoff_base_seconds * 5,
                retry_on=(PlaywrightError, asyncio.TimeoutError, OSError),
                no_retry=(BlockedError, ChallengeRequired, ConfigError, CircuitOpen), label=f"run:{kind}:{pname}")
            breaker.record_success()
            self.repo.log_run(pname, kind, "ok", detail)
            return RunOutcome(True, detail)
        except CircuitOpen as e:
            log.warning("%s", e)
            return RunOutcome(False, str(e))
        except BlockedError as e:
            hours = getattr(e, "cooldown_hours", None)
            breaker.record_failure(str(e), severe=True, cooldown_hours=hours)
            await self.notifier.notify("circuit_open", f"Suspected block - pausing {hours or self.s.safety.breaker_cooldown_hours}h",
                                       f"{pname}: {e}")
            return self._failed(pname, kind, f"blocked: {e}")
        except ChallengeRequired as e:
            breaker.record_failure(str(e))
            return self._failed(pname, kind, f"challenge: {e}")
        except ConfigError as e:
            return self._failed(pname, kind, f"config: {e}")
        except BrowserUnavailable as e:  # our own setup problem (Chrome not running ...): never counts toward the circuit breaker
            await self.notifier.notify("error", f"Browser not available ({kind}, {pname})", str(e))
            return self._failed(pname, kind, f"browser: {e}")
        except Exception as e:  # noqa: BLE001 - global error handler
            if is_browser_fault(e):  # the browser died / was closed under us / lost its connection: its fault, not the site's
                log.error("browser fault during %s/%s: %s", pname, kind, e)
                await self.notifier.notify("error", f"Browser problem ({kind}, {pname})", f"{type(e).__name__}: {e}")
                return self._failed(pname, kind, f"browser: {type(e).__name__}: {str(e).split('Call log')[0].strip()[:300]}")
            log.exception("run failed", extra={"ctx": {"profile": pname, "kind": kind}})
            if breaker.record_failure(f"{type(e).__name__}: {e}"):
                await self.notifier.notify("circuit_open", "Too many failures - pausing", f"{pname}: {e}")
            await self.notifier.notify("error", f"Run failed ({kind}, {pname})", f"{type(e).__name__}: {e}")
            return self._failed(pname, kind, f"{type(e).__name__}: {e}")

    def _failed(self, pname: str, kind: str, detail: str) -> RunOutcome:
        log.error("run %s/%s failed: %s", pname, kind, detail)
        self.repo.log_run(pname, kind, "failed", detail)
        return RunOutcome(False, detail)

    # ---- one attempt --------------------------------------------------------- #
    async def _run_once(self, kind: Kind, profile: ProfileCfg) -> str:
        data = self.s.load_profile_data(profile)
        parts: list[str] = []
        if kind == "linkedin":
            return await self._linkedin_cycle(profile, data, own_breaker=False)
        async with NaukriSession(self.s, profile) as session:
            await ensure_login(session, self.s, self.notifier)
            if kind in ("update", "all") or (kind in APPLYING and self.refresh_due(profile)):  # the profile is refreshed BEFORE any applying
                parts.append(await self._update(session, profile, data))
            if kind in ("all", "cycle", "both"):
                cycles = self.s.effective_search(profile).max_cycles_per_run
                for n in range(1, cycles + 1):  # keep going while each cycle still applies to something
                    profile, data, _ = self.s.live(profile, data)  # titles / locations / limits saved in the UI apply from THIS cycle on
                    parts.append(f"[cycle {n}] " + await self._search(session, profile, data))
                    profile, data, _ = self.s.live(profile, data)
                    parts.append(await self._apply(session, profile, data))
                    if self._applied_var.get() == 0:
                        break
            else:
                if kind == "visibility":
                    parts.append(await self._visibility(session, profile, data))
                if kind == "search":
                    parts.append(await self._search(session, profile, data))
                if kind == "apply":
                    parts.append(await self._apply(session, profile, data))
        if kind == "both":
            parts.append(await self._linkedin_cycle(profile, data, own_breaker=True))
        return "; ".join(parts)

    async def _linkedin_cycle(self, profile: ProfileCfg, data: ProfileData, own_breaker: bool) -> str:
        """One LinkedIn session: log in, search, apply. With own_breaker (inside a 'both' run) a LinkedIn problem is recorded on the
        LinkedIn breaker and reported, but never fails the Naukri half of the run."""
        cfg = self.s.effective_search(profile)
        if not cfg.li_enabled:
            if own_breaker:
                return "linkedin: off for this user"
            raise ConfigError("LinkedIn is switched off for this user: turn on 'Apply on LinkedIn too' (Edit user, LinkedIn)")
        br = self.breaker_for(profile.name + ":linkedin")
        if own_breaker and br.is_open():
            return f"linkedin: paused by the circuit breaker for another {br.remaining_hours():.1f}h"
        try:
            async with LinkedInSession(self.s, profile) as session:
                await li_login(session, self.s, self.notifier)
                refreshed = await self._linkedin_refresh(session, profile)
                _, summary = await self.linkedin.cycle(session, profile, data)
                summary = f"{refreshed}; {summary}" if refreshed else summary
            if own_breaker:
                br.record_success()
            return summary
        except (BlockedError, ChallengeRequired) as e:
            if not own_breaker:
                raise
            br.record_failure(str(e), severe=isinstance(e, BlockedError), cooldown_hours=getattr(e, "cooldown_hours", None))
            await self.notifier.notify("challenge" if isinstance(e, ChallengeRequired) else "circuit_open", f"LinkedIn: {profile.name} needs attention", str(e))
            return f"linkedin: {type(e).__name__}: {e}"
        except ConfigError:
            if not own_breaker:
                raise
            return "linkedin: no LinkedIn login saved for this user"

    async def _linkedin_refresh(self, session, profile: ProfileCfg) -> str:
        """Only for users who switched `li_update_profile` on: re-save the user's own headline (trailing '.' toggled), at most every
        `refresh_every_minutes`. Never fails the run."""
        if not self.s.effective_search(profile).li_update_profile:
            return ""
        every = self.s.effective_update(profile).refresh_every_minutes
        key = f"li_profile_refreshed_at:{profile.name}"
        if every and time.time() - float(self.repo.kv_get(key, "0") or 0) < every * 60 - 30:
            return ""
        self.repo.kv_set(key, str(time.time()))
        from app.linkedin.profile_refresh import refresh_headline
        try:
            res = await refresh_headline(session.page, self.s.browser)
        except (BlockedError, ChallengeRequired):
            raise
        except Exception as e:  # noqa: BLE001
            res = f"failed: {type(e).__name__}: {str(e).split('Call log')[0].strip()[:140]}"
        log.info("linkedin profile refresh", extra={"ctx": {"profile": profile.name, "result": res}})
        return f"linkedin profile refresh: {res}"

    async def _visibility(self, session: NaukriSession, profile: ProfileCfg, data: ProfileData) -> str:
        """Read-only: measure what recruiters ask for in live listings for this user's titles, and write a visibility plan."""
        from app.optimizer.market import scan_market
        from app.optimizer.plan import build_plan, polish, save_plan
        cfg = self.s.effective_search(profile)
        set_stage("visibility:market scan")
        stats = await scan_market(self.searcher, session.page, cfg, data)
        plan = build_plan(data, stats, cfg.keywords)
        if self.llm is not None and self.llm.name != "none":
            plan = await polish(plan, data, self.llm)
        folder = Path(profile.folder) if profile.folder else Path(self.s.storage.data_dir) / "profiles" / profile.name
        save_plan(folder, plan)
        return (f"visibility: {stats.jobs_scanned} listings scanned, your skills cover {plan['coverage_pct']}% of what they ask for, "
                f"{len(plan['gaps'])} in-demand skills are not on your CV")

    def refresh_due(self, profile: ProfileCfg) -> bool:
        """Is this user's Naukri profile due for its tiny refresh? Every `refresh_every_minutes` (per user; 0 = before every run), measured from the
        last refresh that actually saved something. Runs that apply to jobs call this first, whoever started them (button, repeat schedule)."""
        every = self.s.effective_update(profile).refresh_every_minutes
        last = float(self.repo.kv_get(f"profile_refreshed_at:{profile.name}", "0") or 0)
        return every == 0 or time.time() - last >= every * 60 - 30  # 30 s of slack so a 30-min schedule refreshes every round

    async def _update(self, session: NaukriSession, profile: ProfileCfg, data: ProfileData) -> str:
        TRACKER.set("profile_refresh", "Updating headline and summary")
        res = await self.updater.run(session, profile, data, self.s.effective_update(profile))
        if any(v == "done" for v in res.values()):
            self.repo.kv_set(f"profile_refreshed_at:{profile.name}", str(time.time()))  # a failed refresh is retried by the next run
        summary = ", ".join(f"{k}={v}" for k, v in res.items()) or "no actions enabled"
        return f"profile update: {summary}"

    async def _search(self, session: NaukriSession, profile: ProfileCfg, data: ProfileData) -> str:
        """Newest-first search ladder: look at the freshest window, and only widen to older windows when no
        relevant job is left waiting (queued backlog empty and nothing new queued at this level)."""
        base = self.s.effective_search(profile)
        page = session.page
        TRACKER.set("searching", "Looking for new jobs")
        totals = dict(found=0, new=0, queued=0, skipped=0, external=0)
        steps: list[str] = []
        for age in base.freshness_ladder_days or [base.freshness_days or 3]:
            if self.repo.count_queued(profile.name) > 0 and steps:
                steps.append(f"stop: queued backlog remains, not widening past {steps[-1]}")
                break
            cfg = base.model_copy(update={"freshness_days": age, "freshness_hours": None})
            listings = await self.searcher.fetch_listings(page, cfg, data)
            new = [j for j in listings if not self.repo.job_exists(profile.name, j.job_id)][:base.max_jobs_evaluated_per_run]
            q = await self._evaluate_new(page, profile, data, base, new)
            totals["found"] += len(listings); totals["new"] += len(new)
            for k in ("queued", "skipped", "external"):
                totals[k] += q[k]
            steps.append(f"{age}d: {len(listings)} found/{len(new)} new/{q['queued']} queued")
            if q["queued"] > 0 or self.repo.count_queued(profile.name) > 0:
                break  # relevant jobs are waiting at this freshness level; apply them before going older
        if base.use_nvites:
            try:
                TRACKER.set("nvites", "Checking recruiter invitations")
                nv = [j for j in await self.searcher.fetch_nvites(page) if not self.repo.job_exists(profile.name, j.job_id)]
                nq = 0
                for job in nv:
                    res = await self.matcher.evaluate(job, data, base)
                    ok = res.passed or res.reject_reason.startswith("score ")  # a recruiter chose you: only the score bar is waived
                    self.repo.add_job(profile.name, job.to_dict(), m.QUEUED if ok else m.SKIPPED, res.score,
                                      "NVite (recruiter invitation)" if ok else res.reject_reason)
                    nq += ok
                steps.append(f"nvites: {len(nv)} new/{nq} queued")
            except BlockedError:
                raise
            except Exception as e:  # noqa: BLE001
                log.warning("NVites scan failed: %s", e)
        if base.use_early_access and not base.early_access_share_all:  # share_all handles early access during the apply stage
            try:
                TRACKER.set("early_access_interest", "Looking at early-access jobs")
                ea = [j for j in await self.searcher.fetch_early_access(page)
                      if not self.repo.job_exists(profile.name, j.job_id)][:base.max_jobs_evaluated_per_run]
                eq = 0
                for job in ea:
                    res = await self.matcher.evaluate(job, data, base)
                    ok = res.passed
                    self.repo.add_job(profile.name, job.to_dict(), m.QUEUED if ok else m.SKIPPED, res.score,
                                      ", ".join(res.reasons) if ok else res.reject_reason)
                    eq += ok
                steps.append(f"early-access: {len(ea)} new/{eq} queued")
            except BlockedError:
                raise
            except Exception as e:  # noqa: BLE001 - early access must never break the main flow
                log.warning("early-access scan failed: %s", e)
        return "search: " + "; ".join(steps) + f" | totals {totals}"

    async def _evaluate_new(self, page, profile: ProfileCfg, data: ProfileData, cfg: SearchCfg, new: list[JobPosting]) -> dict[str, int]:
        out = dict(queued=0, skipped=0, external=0)
        for i, job in enumerate(new, 1):
            TRACKER.set("evaluating", f"{job.title} at {job.company}", job=job, step=f"{i}/{len(new)}")
            profile, data, cfg = self.s.live(profile, data)  # latest saved preferences for every job
            try:
                await self.searcher.fetch_details(page, job)
            except PageLoadError as e:  # not recorded -> re-discovered and retried on the next search
                log.warning("skipping unloadable job page for now: %s", e)
                continue
            if job.external_apply and not cfg.apply_on_company_site:
                self.repo.add_job(profile.name, job.to_dict(), m.EXTERNAL, None, "apply on company site")
                out["external"] += 1
                continue
            res = await self.matcher.evaluate(job, data, cfg)
            if res.passed:
                self.repo.add_job(profile.name, job.to_dict(), m.QUEUED, res.score, ", ".join(res.reasons))
                out["queued"] += 1
            else:
                self.repo.add_job(profile.name, job.to_dict(), m.SKIPPED, res.score, res.reject_reason)
                out["skipped"] += 1
            log.info("evaluated", extra={"ctx": {"title": job.title, "company": job.company, "posted": job.posted_text,
                                                  "score": res.score, "passed": res.passed,
                                                  "why": res.reject_reason or res.reasons}})
        return out

    async def _apply(self, session: NaukriSession, profile: ProfileCfg, data: ProfileData) -> str:
        cfg: SearchCfg = self.s.effective_search(profile)
        self._applied_var.set(0)
        unlimited = 10 ** 9  # a cap of 0 means "no limit"
        per_day = cfg.max_applications_per_day or unlimited
        per_run = cfg.max_applications_per_run or unlimited
        budget = min(per_run, per_day - self.repo.count_applied_today(profile.name))
        if budget <= 0:
            return f"apply: daily limit reached ({cfg.max_applications_per_day})"
        queue = self.repo.queued_jobs(profile.name, min(budget, unlimited))
        applier = self._applier_var.get() or self.applier
        applier.external.configure(cfg.external_create_accounts, cfg.external_max_attempts, cfg.external_max_steps,
                                   profile.folder or f"config/profiles/{profile.name}", cfg.external_mode, self.s.agent_apply)

        applied, lines = 0, []
        if cfg.use_early_access and cfg.early_access_share_all:
            try:
                set_stage("apply:early-access share-all")
                early = await applier.share_all_early(session.page, cfg.company_blacklist, budget)
                for job, res in early:
                    if self.repo.job_exists(profile.name, job.job_id):
                        if res.status in (m.APPLIED, m.FAILED):
                            self.repo.set_job_status(profile.name, job.job_id, res.status, res.reason)
                    else:
                        self.repo.add_job(profile.name, job.to_dict(), res.status, None, res.reason)
                    if res.status == m.APPLIED:
                        applied += 1
                        lines.append(f"[applied] {job.title} @ {job.company} - early access: interest shared")
                n_ok = sum(r.status == m.APPLIED for _, r in early)
                log.info("early-access share-all", extra={"ctx": {"cards": len(early), "shared": n_ok,
                                                                  "already": sum(r.reason == "interest already shared" for _, r in early)}})
                await session.save_state()
                budget -= n_ok
            except BlockedError:
                raise
            except Exception as e:  # noqa: BLE001 - early access must never break the main flow
                log.warning("early-access share-all failed: %s", e)
        for row in queue:
            job = JobPosting(**{k: v for k, v in row["data"].items() if k in JobPosting.__dataclass_fields__})
            tag = f"{job.title} @ {job.company} (score {row['score']})"
            profile, data, cfg = self.s.live(profile, data)  # preferences saved in the UI while this run is going apply to THIS job
            if (why := self.matcher.preference_conflict(job, cfg)):
                self.repo.set_job_status(profile.name, job.job_id, m.SKIPPED, f"{why} (your preferences changed)")
                lines.append(f"[skipped] {tag} - {why}")
                continue
            if (cfg.max_applications_per_run and applied >= cfg.max_applications_per_run) or (
                    cfg.max_applications_per_day and self.repo.count_applied_today(profile.name) >= cfg.max_applications_per_day):
                lines.append("[stopped] a lower application limit was saved during this run")
                break
            TRACKER.set("applying", f"{job.title} at {job.company}", job=job, step=f"{queue.index(row) + 1}/{len(queue)}")
            result = await (self._applier_var.get() or self.applier).apply(session.page, job, data, profile.name, profile.resume_path, cfg.apply_on_company_site,
                                              cfg.external_exclude_companies)
            self.repo.set_job_status(profile.name, job.job_id, result.status, result.reason)
            log.info("apply result", extra={"ctx": {"job": tag, "status": result.status, "reason": result.reason}})
            lines.append(f"[{result.status}] {tag} - {result.reason}")
            if result.status == m.APPLIED:
                applied += 1
            await session.save_state()
            if applied >= budget:
                break
            lo, hi = (cfg.delay_between_applications_seconds + [60, 60])[:2]
            TRACKER.set("applying", "Pausing briefly before the next job (like a person would)", step=f"{queue.index(row) + 1}/{len(queue)}")
            await asyncio.sleep(random.uniform(lo, max(lo, hi)))

        if lines:
            await self.notifier.notify("apply_summary", f"{profile.name}: {applied} applied", "\n".join(lines))
        self._applied_var.set(applied)
        return f"apply: {applied} applied of {len(queue)} queued"
