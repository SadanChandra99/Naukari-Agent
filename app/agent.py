"""Orchestrator: wires login -> profile update / job search / job apply for one profile."""
from __future__ import annotations

import asyncio
import contextvars
import logging
import random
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
from app.errors import BlockedError, ChallengeRequired, CircuitOpen, ConfigError, PageLoadError
from app.jobs import JobPosting
from app.naukri.browser import NaukriSession
from app.naukri.job_apply import JobApplier
from app.naukri.job_search import JobSearcher
from app.naukri.login import ensure_login
from app.naukri.profile_updater import ProfileUpdater
from app.notify import Notifier
from app.safety import CircuitBreaker
from app.util import retry_async

log = logging.getLogger(__name__)
Kind = Literal["update", "search", "apply", "cycle", "all"]  # cycle = search+apply loop, no profile update


@dataclass
class RunOutcome:
    ok: bool
    detail: str


class Agent:
    def __init__(self, settings: Settings, repo: Repository, notifier: Notifier, llm: LLMProvider) -> None:
        self.s, self.repo, self.notifier, self.llm = settings, repo, notifier, llm
        self._last_applied = 0
        self._breakers: dict[str, CircuitBreaker] = {}
        self._applier_var: contextvars.ContextVar[JobApplier | None] = contextvars.ContextVar("applier", default=None)
        self.context = load_context(settings.context_file, settings.context_max_chars)
        self.matcher = Matcher(llm, self.context.llm_brief)
        self.qa = QAAgent(settings.qa, repo, llm, self.context.llm_brief)
        self.updater = ProfileUpdater(settings, repo)
        self.searcher = JobSearcher(settings.browser)
        self.applier = JobApplier(settings.browser, settings.qa, self.qa, notifier, settings.browser.headless)

    def breaker_for(self, profile: str) -> CircuitBreaker:
        if profile not in self._breakers:
            self._breakers[profile] = CircuitBreaker(self.repo, self.s.safety, scope=profile)
        return self._breakers[profile]

    def _new_applier(self) -> JobApplier:
        """JobApplier keeps per-apply state (resume path, person name), so every run gets its own instance."""
        return JobApplier(self.s.browser, self.s.qa, self.qa, self.notifier, self.s.browser.headless)

    # ---- public entrypoint: never raises ------------------------------------ #
    async def run(self, kind: Kind, profile_name: str) -> RunOutcome:
        pname = profile_name
        breaker = self.breaker_for(pname)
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
            breaker.record_failure(str(e), severe=True)
            await self.notifier.notify("circuit_open", f"Suspected block - pausing {self.s.safety.breaker_cooldown_hours}h",
                                       f"{pname}: {e}")
            return self._failed(pname, kind, f"blocked: {e}")
        except ChallengeRequired as e:
            breaker.record_failure(str(e))
            return self._failed(pname, kind, f"challenge: {e}")
        except ConfigError as e:
            return self._failed(pname, kind, f"config: {e}")
        except Exception as e:  # noqa: BLE001 - global error handler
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
        async with NaukriSession(self.s, profile) as session:
            await ensure_login(session, self.s, self.notifier)
            if kind in ("update", "all"):
                parts.append(await self._update(session, profile, data))
            if kind in ("all", "cycle"):
                cycles = self.s.effective_search(profile).max_cycles_per_run
                for n in range(1, cycles + 1):  # keep going while each cycle still applies to something
                    parts.append(f"[cycle {n}] " + await self._search(session, profile, data))
                    parts.append(await self._apply(session, profile, data))
                    if self._last_applied == 0:
                        break
            else:
                if kind == "search":
                    parts.append(await self._search(session, profile, data))
                if kind == "apply":
                    parts.append(await self._apply(session, profile, data))
        return "; ".join(parts)

    async def _update(self, session: NaukriSession, profile: ProfileCfg, data: ProfileData) -> str:
        res = await self.updater.run(session, profile, data, self.s.effective_update(profile))
        summary = ", ".join(f"{k}={v}" for k, v in res.items()) or "no actions enabled"
        return f"profile update: {summary}"

    async def _search(self, session: NaukriSession, profile: ProfileCfg, data: ProfileData) -> str:
        """Newest-first search ladder: look at the freshest window, and only widen to older windows when no
        relevant job is left waiting (queued backlog empty and nothing new queued at this level)."""
        base = self.s.effective_search(profile)
        page = session.page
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
        if base.use_early_access:
            try:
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
        for job in new:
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
        self._last_applied = 0
        unlimited = 10 ** 9  # a cap of 0 means "no limit"
        per_day = cfg.max_applications_per_day or unlimited
        per_run = cfg.max_applications_per_run or unlimited
        budget = min(per_run, per_day - self.repo.count_applied_today(profile.name))
        if budget <= 0:
            return f"apply: daily limit reached ({cfg.max_applications_per_day})"
        queue = self.repo.queued_jobs(profile.name, min(budget, unlimited))

        applied, lines = 0, []
        for row in queue:
            job = JobPosting(**{k: v for k, v in row["data"].items() if k in JobPosting.__dataclass_fields__})
            tag = f"{job.title} @ {job.company} (score {row['score']})"
            if cfg.dry_run:
                log.info("DRY RUN - would apply: %s %s", tag, job.url)
                lines.append(f"[dry-run] {tag}")
                continue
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
            await asyncio.sleep(random.uniform(lo, max(lo, hi)))

        if lines:
            await self.notifier.notify("apply_summary", f"{profile.name}: {applied} applied" +
                                       (" (dry run)" if cfg.dry_run else ""), "\n".join(lines))
        self._last_applied = applied
        return f"apply: {applied} applied of {len(queue)} queued" + (" (dry run)" if cfg.dry_run else "")
