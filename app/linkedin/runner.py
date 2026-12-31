"""LinkedIn search + apply cycle for one user. Mirrors the Naukri flow: freshest first, score with the shared Matcher, queue, apply,
verify, record. READ-ONLY on the user's LinkedIn profile (see guard.py)."""
from __future__ import annotations

import asyncio
import logging
import random
import re
from pathlib import Path

from app.ai.matcher import Matcher
from app.ai.qa_agent import QAAgent
from app.config import ProfileCfg, ProfileData, SearchCfg, Settings
from app.db import models as m
from app.db.repository import Repository
from app.errors import BlockedError, ChallengeRequired
from app.jobs import JobPosting
from app.linkedin.easy_apply import DailyLimitReached, EasyApplier
from app.linkedin.external_handoff import ExternalHandoff
from app.linkedin.job_search import LinkedInSearcher, li_search_terms
from app.linkedin.session import LinkedInSession, dump_debug, li_goto, set_debug_dir
from app.naukri.browser import set_stage
from app.runtime.activity import TRACKER
from app.naukri.external_apply import ExternalApplier
from app.naukri.job_apply import ApplyResult
from app.notify import Notifier

log = logging.getLogger(__name__)
UNLIMITED = 10 ** 9


def li_cfg(cfg: SearchCfg, data: ProfileData) -> SearchCfg:
    """The search settings the shared Matcher should judge LinkedIn jobs by (LinkedIn titles/cities fall back to the general ones)."""
    kws, locs = li_search_terms(cfg, data)
    return cfg.model_copy(update={"keywords": kws, "locations": locs})


class LinkedInRunner:
    def __init__(self, settings: Settings, repo: Repository, matcher: Matcher, qa: QAAgent, notifier: Notifier) -> None:
        self.s, self.repo, self.matcher, self.qa, self.notifier = settings, repo, matcher, qa, notifier
        self.searcher = LinkedInSearcher(settings.browser, repo)
        set_debug_dir(f"{settings.storage.data_dir}/debug")

    # ---- search -------------------------------------------------------------------------------- #
    async def search(self, session: LinkedInSession, profile: ProfileCfg, data: ProfileData) -> str:
        base = self.s.effective_search(profile)
        cfg = li_cfg(base, data)
        page, steps = session.page, []
        for age in base.freshness_ladder_days or [base.freshness_days or 3]:
            if self.repo.count_queued(profile.name, "linkedin") > 0 and steps:
                steps.append(f"stop: queued backlog remains, not widening past {steps[-1]}")
                break
            set_stage("linkedin:search")
            listings = await self.searcher.fetch_listings(page, base, data, age)
            new = [j for j in listings if not self.repo.job_exists(profile.name, j.job_id)][:base.li_max_jobs_evaluated_per_run]
            q = await self._evaluate(page, profile, data, base, cfg, new)
            steps.append(f"{age}d: {len(listings)} found/{len(new)} new/{q['queued']} queued")
            if q["queued"] > 0 or self.repo.count_queued(profile.name, "linkedin") > 0:
                break
        return "linkedin search: " + "; ".join(steps)

    async def _evaluate(self, page, profile: ProfileCfg, data: ProfileData, base: SearchCfg, cfg: SearchCfg, new: list[JobPosting]) -> dict[str, int]:
        out = dict(queued=0, skipped=0)
        for i, job in enumerate(new, 1):
            TRACKER.set("evaluating", f"{job.title} at {job.company}", job=job, step=f"{i}/{len(new)}")
            profile, data, base = self.s.live(profile, data)  # latest saved preferences for every job
            cfg = li_cfg(base, data)
            try:
                await self.searcher.enrich(page, job)
            except BlockedError:
                raise
            except Exception as e:  # noqa: BLE001 - not recorded: rediscovered and retried next time
                log.warning("linkedin job page skipped for now: %s", type(e).__name__)
                continue
            why = ""
            if job.already_applied:
                why = "already applied on LinkedIn"
            elif job.apply_type == "easy_apply" and not base.li_easy_apply:
                why = "Easy Apply is switched off for this user"
            elif job.apply_type == "external" and not base.li_external_apply:
                why = "applying on company sites is switched off for this user"
            elif not job.apply_type:
                why = "no apply button on the job page"
            if why:
                self.repo.add_job(profile.name, job.to_dict(), m.SKIPPED, None, why)
                out["skipped"] += 1
                continue
            res = await self.matcher.evaluate(job, data, cfg)
            if res.passed:
                self.repo.add_job(profile.name, job.to_dict(), m.QUEUED, res.score, f"{job.apply_type}: " + ", ".join(res.reasons))
                out["queued"] += 1
            else:
                self.repo.add_job(profile.name, job.to_dict(), m.SKIPPED, res.score, res.reject_reason)
                out["skipped"] += 1
            await asyncio.sleep(random.uniform(1.5, 3.0) * self.s.browser.delay_max_seconds)  # reading jobs at human speed keeps LinkedIn from rate-limiting the account
        return out

    # ---- search + apply, interleaved ------------------------------------------------------------- #
    def titles_for_this_run(self, profile: ProfileCfg, cfg: SearchCfg, data: ProfileData) -> tuple[list[str], list[str]]:
        """A run searches `li_titles_per_run` of the user's titles (all their cities); the next run takes the next ones. With 13 titles x 4 cities
        every title would otherwise mean 100+ result pages (20+ minutes) before the first application."""
        keywords, locations = li_search_terms(cfg, data)
        n = cfg.li_titles_per_run
        if len(keywords) <= n:
            return keywords, locations
        key = f"li_rot:{profile.name}"
        start = int(self.repo.kv_get(key, "0") or 0) % len(keywords)
        picked = [keywords[(start + i) % len(keywords)] for i in range(n)]
        self.repo.kv_set(key, str((start + n) % len(keywords)))
        return picked, locations

    async def cycle(self, session: LinkedInSession, profile: ProfileCfg, data: ProfileData) -> tuple[int, str]:
        """Search one title in one city, evaluate what is new, and APPLY to what was queued before moving to the next search, so the first
        application happens within a minute or two instead of after the whole search. Stops at the per-run / per-day cap."""
        base = self.s.effective_search(profile)
        cfg = li_cfg(base, data)
        titles, locations = self.titles_for_this_run(profile, base, data)
        per_run = base.li_max_applications_per_run or UNLIMITED
        applied, evaluated, notes = 0, 0, []
        for age in base.freshness_ladder_days or [base.freshness_days or 3]:
            found_any = False
            for loc in locations or [""]:
                for kw in titles:
                    if applied >= per_run or evaluated >= base.li_max_jobs_evaluated_per_run:
                        break
                    set_stage(f"linkedin:search {kw} / {loc or 'anywhere'}")
                    listings = await self.searcher.fetch_batch(session.page, base, data, kw, loc, age)
                    new = [j for j in listings if not self.repo.job_exists(profile.name, j.job_id)][:base.li_max_jobs_evaluated_per_run - evaluated]
                    q = await self._evaluate(session.page, profile, data, base, cfg, new)
                    evaluated += len(new)
                    found_any = found_any or bool(listings)
                    log.info("linkedin search", extra={"ctx": {"title": kw, "city": loc, "window_days": age, "cards": len(listings), "new": len(new),
                                                               "queued": q["queued"], "skipped": q["skipped"]}})
                    notes.append(f"{kw}/{loc}/{age}d: {len(listings)} cards, {len(new)} new, {q['queued']} queued")
                    if self.repo.count_queued(profile.name, "linkedin") > 0:
                        n, _ = await self.apply(session, profile, data, max_to_apply=per_run - applied)
                        applied += n
                if applied >= per_run or evaluated >= base.li_max_jobs_evaluated_per_run:
                    break
            if applied or evaluated or found_any:
                break  # something to work with at this freshness: do not widen to older jobs
        if applied < per_run and self.repo.count_queued(profile.name, "linkedin") > 0:  # jobs queued earlier (or left over): never leave them waiting
            n, _ = await self.apply(session, profile, data, max_to_apply=per_run - applied)
            applied += n
        return applied, (f"linkedin: {applied} applied, {evaluated} new jobs read; titles this run: {', '.join(titles)}; " + "; ".join(notes[-6:]))

    async def _reconcile_with_tracker(self, page, name: str, job_ids: list[str]) -> str:
        """Cross-check with LinkedIn's own 'Jobs > Job tracker > Applied' list (read-only). Reported, never used to change a result: an application
        sent on a company website only shows there if LinkedIn was told about it."""
        try:
            await li_goto(page, "https://www.linkedin.com/jobs-tracker/?stage=applied", self.s.browser)
            await asyncio.sleep(2)
            hrefs = await page.eval_on_selector_all("a[href*='/jobs/view/'], a[href*='currentJobId=']", "els => els.map(e => e.href)")
            listed = {m_ for h in hrefs for m_ in re.findall(r"(?:/jobs/view/|currentJobId=)(\d+)", h)}
            if not listed:
                await dump_debug(page, "tracker-empty")
            mine = [j for j in job_ids if j.split(":", 1)[-1] in listed]
            msg = f"LinkedIn Job tracker > Applied lists {len(mine)} of today's {len(job_ids)} LinkedIn applications ({len(listed)} jobs shown on the page)"
        except BlockedError:
            raise
        except Exception as e:  # noqa: BLE001 - a check, never a failure
            msg = f"could not read LinkedIn's Job tracker ({type(e).__name__})"
        log.info("linkedin tracker check", extra={"ctx": {"profile": name, "result": msg}})
        return msg

    # ---- apply ---------------------------------------------------------------------------------- #
    async def apply(self, session: LinkedInSession, profile: ProfileCfg, data: ProfileData, max_to_apply: int | None = None) -> tuple[int, str]:
        cfg = self.s.effective_search(profile)
        limit_key = f"li_limit:{profile.name}"
        if self.repo.kv_get(limit_key) == self.repo.today():
            return 0, "linkedin apply: LinkedIn's daily limit was reached earlier today"
        per_day = cfg.li_max_applications_per_day or UNLIMITED
        per_run = cfg.li_max_applications_per_run or UNLIMITED
        if max_to_apply is not None:
            per_run = min(per_run, max_to_apply)
        budget = min(per_run, per_day - self.repo.count_applied_today(profile.name, "linkedin"))
        if budget <= 0:
            return 0, f"linkedin apply: daily limit reached ({cfg.li_max_applications_per_day})"
        queue = self.repo.queued_jobs(profile.name, min(budget, UNLIMITED), "linkedin")
        ext = ExternalApplier(self.s.browser, self.qa, self.notifier, self.s.browser.headless)
        ext.configure(cfg.li_create_accounts, cfg.external_max_attempts, cfg.external_max_steps, profile.folder or f"config/profiles/{profile.name}",
                      cfg.external_mode, self.s.agent_apply)
        proof = Path(self.s.storage.data_dir) / "proof" / profile.name  # a screenshot of every confirmation page
        easy, handoff = EasyApplier(self.s.browser, self.qa, ext, proof_dir=proof), ExternalHandoff(self.s.browser, ext, cfg.li_skip_sites, proof)
        applied, lines, page = 0, [], session.page
        for row in queue:
            job = JobPosting(**{k: v for k, v in row["data"].items() if k in JobPosting.__dataclass_fields__})
            tag = f"{job.title} @ {job.company} (score {row['score']})"
            profile, data, cfg = self.s.live(profile, data)  # preferences saved in the UI mid-run apply to this job
            if (why := self.matcher.preference_conflict(job, cfg)):
                self.repo.set_job_status(profile.name, job.job_id, m.SKIPPED, f"{why} (your preferences changed)")
                lines.append(f"[skipped] {tag} - {why}")
                continue
            if (cfg.li_max_applications_per_run and applied >= cfg.li_max_applications_per_run) or (
                    cfg.li_max_applications_per_day and self.repo.count_applied_today(profile.name, "linkedin") >= cfg.li_max_applications_per_day):
                lines.append("[stopped] a lower application limit was saved during this run")
                break
            TRACKER.set("applying", f"{job.title} at {job.company}" + (" (company site)" if job.apply_type != "easy_apply" else " (Easy Apply)"),
                        job=job, step=f"{queue.index(row) + 1}/{len(queue)}")
            set_stage("linkedin:apply")
            try:
                engine = easy if job.apply_type == "easy_apply" else handoff
                res = await engine.apply(page, job, data, profile.name, profile.resume_path)
            except DailyLimitReached as e:
                self.repo.kv_set(limit_key, self.repo.today())
                lines.append(f"[stopped] {e}")
                break
            except (BlockedError, ChallengeRequired):
                raise
            except Exception as e:  # noqa: BLE001 - one slow / broken company site must never end the run for the other jobs
                if not session.browser.is_connected():  # the browser itself is gone: end the run (the manager restarts it) instead of failing every queued job
                    raise
                msg = str(e).split("Call log")[0].strip()[:160]
                res = ApplyResult(m.FAILED, f"company site problem: {type(e).__name__}: {msg}")
                try:  # the page may be stuck on the dead site: get back to a clean LinkedIn page
                    for extra in session.context.pages[1:]:
                        await extra.close()
                    await page.goto("about:blank")
                except Exception:  # noqa: BLE001
                    pass
            self.repo.set_job_status(profile.name, job.job_id, res.status, res.reason)
            log.info("linkedin apply result", extra={"ctx": {"job": tag, "status": res.status, "reason": res.reason[:160]}})
            lines.append(f"[{res.status}] {tag} - {res.reason}")
            if res.status == m.APPLIED:
                applied += 1
            await session.save_state()
            if applied >= budget:
                break
            lo, hi = (cfg.delay_between_applications_seconds + [60, 60])[:2]
            TRACKER.set("applying", "Pausing briefly before the next job (like a person would)", step=f"{queue.index(row) + 1}/{len(queue)}")
            await asyncio.sleep(random.uniform(lo, max(lo, hi)))
        if applied:
            TRACKER.set("verifying_applied", "Checking LinkedIn's Job tracker")
            lines.append(await self._reconcile_with_tracker(page, profile.name, [j for j in self.repo.applied_today_ids(profile.name, "linkedin")]))
        if lines:
            await self.notifier.notify("apply_summary", f"{profile.name} on LinkedIn: {applied} applied", "\n".join(lines))
        return applied, f"linkedin apply: {applied} applied of {len(queue)} queued"
