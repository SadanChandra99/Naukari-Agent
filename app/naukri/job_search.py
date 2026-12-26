"""Job discovery. HTML is snapshotted and parsed with BeautifulSoup so parsing is unit-testable offline."""
from __future__ import annotations

import logging
import re
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup, Tag
from playwright.async_api import Page

from app.config import BrowserCfg, ProfileData, SearchCfg
from app.errors import AgentError
from app.jobs import JobPosting
from app.naukri.browser import exists, goto, human_pause
from app.naukri.selectors import sel
from app.util import clean_job_title

log = logging.getLogger(__name__)
BASE = "https://www.naukri.com"
RECOMMENDED_URL = f"{BASE}/mnjuser/recommendedjobs"


# --------------------------------------------------------------------------- #
# Pure parsing helpers
# --------------------------------------------------------------------------- #
def extract_job_id(url: str) -> str:
    m = re.search(r"-(\d{8,})(?:\?|$|#)", url) or re.search(r"(\d{9,})", url)
    return m.group(1) if m else re.sub(r"\W+", "_", url.split("?")[0])[-60:]


def parse_experience(text: str) -> tuple[float | None, float | None]:
    """'3-5 Yrs' -> (3, 5); '2+ Yrs' -> (2, None); 'Fresher' -> (0, 1)."""
    t = text.lower().replace(",", "")
    if m := re.search(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)", t):
        return float(m[1]), float(m[2])
    if m := re.search(r"(\d+(?:\.\d+)?)\s*\+?", t):
        return float(m[1]), None
    return (0.0, 1.0) if "fresher" in t else (None, None)


def parse_salary(text: str) -> tuple[float | None, float | None]:
    """'10-15 Lacs PA' -> (10, 15) LPA; '1,00,000-2,00,000 PA' handled; 'Not disclosed' -> (None, None)."""
    t = text.lower().replace(",", "")
    if "not disclosed" in t or not re.search(r"\d", t):
        return None, None
    m = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|to)\s*(\d+(?:\.\d+)?)", t)
    lo, hi = (float(m[1]), float(m[2])) if m else (float(re.search(r"\d+(?:\.\d+)?", t)[0]), None)  # type: ignore[index]
    if "lac" in t or "lpa" in t or "lakh" in t:
        return lo, hi
    if "cr" in t:
        return lo * 100, hi * 100 if hi else None
    if lo > 1000:  # raw rupees per annum
        return lo / 100000, (hi / 100000 if hi else None)
    return lo, hi


def posted_age_hours(text: str) -> float | None:
    """'Just now' -> 0.01h, '5 minutes ago' -> 0.083h, '2 Hours Ago', '1 Day Ago', 'Few Hours Ago' (~4h estimate)."""
    t = text.lower()
    if "just now" in t or "moments" in t:
        return 0.01
    if m := re.search(r"(\d+)\s*([mhd])\s*ago", t):  # compact form used on early-access cards: 2d ago / 5h ago / 10m ago
        return float(m[1]) * {"m": 1 / 60, "h": 1, "d": 24}[m[2]]
    if m := re.search(r"(\d+)\+?\s*(?:min|minute)s?", t):
        return float(m[1]) / 60
    if m := re.search(r"(\d+)\+?\s*(?:hour|hr)s?", t):
        return float(m[1])
    if "few hours" in t:
        return 4.0
    if "today" in t:
        return 12.0
    if "yesterday" in t:
        return 24.0
    if m := re.search(r"(\d+)\+?\s*day", t):
        return float(m[1]) * 24
    if "week" in t:
        m = re.search(r"(\d+)", t)
        return float(m[1] if m else 1) * 24 * 7
    return None


_POSTED_RX = re.compile(r"posted\s*:?\s*(just now|few hours ago|today|yesterday|\d+\+?\s*\w+\s+ago)", re.I)


def _first(root: Tag | BeautifulSoup, key: str) -> Tag | None:
    for css in sel(key):
        try:
            el = root.select_one(css)
        except Exception:  # noqa: BLE001 - invalid CSS for soupsieve
            continue
        if el:
            return el
    return None


def _all(root: Tag | BeautifulSoup, key: str) -> list[Tag]:
    for css in sel(key):
        try:
            els = root.select(css)
        except Exception:  # noqa: BLE001
            continue
        if els:
            return els
    return []


def _text(el: Tag | None) -> str:
    return " ".join(el.get_text(" ", strip=True).split()) if el else ""


def parse_cards(html: str, source: str = "search") -> list[JobPosting]:
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[JobPosting] = []
    for card in _all(soup, "card"):
        link = _first(card, "card_title")
        href = link.get("href") if link else None
        if not href:
            continue
        url = urljoin(BASE, str(href))
        exp_text, sal_text = _text(_first(card, "card_exp")), _text(_first(card, "card_salary"))
        emin, emax = parse_experience(exp_text)
        smin, smax = parse_salary(sal_text)
        posted = _text(_first(card, "card_posted"))
        jobs.append(JobPosting(
            job_id=extract_job_id(url), url=url.split("?")[0], raw_url=url, title=_text(link),
            company=_text(_first(card, "card_company")), location=_text(_first(card, "card_location")),
            experience_text=exp_text, exp_min=emin, exp_max=emax, salary_text=sal_text,
            salary_min_lpa=smin, salary_max_lpa=smax,
            skills=[_text(li) for li in _all(card, "card_skills") if _text(li)],
            description=_text(_first(card, "card_desc")), posted_text=posted,
            posted_hours=posted_age_hours(posted), source=source))
    return jobs


EARLY_ACCESS_URL = f"{BASE}/mnjuser/recommended-earjobs"


def parse_early_cards(html: str) -> list[JobPosting]:
    """Early-access cards (roles recruiters are hiring for before posting). No job page/id exists, so the id is a
    stable hash of the card's visible fields."""
    import hashlib
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[JobPosting] = []
    for card in _all(soup, "early_card"):
        link = _first(card, "card_title")
        if not link:
            continue
        exp_text, sal_text = _text(_first(card, "card_exp")), _text(_first(card, "card_salary"))
        emin, emax = parse_experience(exp_text)
        smin, smax = parse_salary(sal_text)
        posted = _text(_first(card, "card_posted"))
        title, loc = _text(link), _text(_first(card, "card_location"))
        comp = _text(_first(card, "card_company"))
        jid = "ea-" + hashlib.sha1(f"{title}|{comp}|{loc}|{exp_text}|{sal_text}".encode()).hexdigest()[:12]
        jobs.append(JobPosting(job_id=jid, url=EARLY_ACCESS_URL, title=title, company=comp, location=loc,
                               experience_text=exp_text, exp_min=emin, exp_max=emax, salary_text=sal_text,
                               salary_min_lpa=smin, salary_max_lpa=smax,
                               skills=[_text(li) for li in _all(card, "card_skills") if _text(li)],
                               posted_text=posted, posted_hours=posted_age_hours(posted), source="early_access"))
    return jobs


NVITES_URL = f"{BASE}/mnjuser/inbox"
_MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}


def parse_nvites(html: str) -> list[JobPosting]:
    """NVites = recruiter invitations to apply. Id is a stable hash of the card's visible fields."""
    import hashlib
    from datetime import datetime
    soup = BeautifulSoup(html, "html.parser")
    jobs: list[JobPosting] = []
    for card in _all(soup, "card_nvite"):
        title = _text(_first(card, "card_nvite_title"))
        if not title:
            continue
        comp_raw = _text(_first(card, "card_nvite_company"))
        company = re.sub(r"^.*?\bPosted by\s+", "", comp_raw, flags=re.I)  # 'Hiring for Foreign MNC Posted by <consultancy>'
        company = re.split(r"\s+\d[\d.]*\s*Reviews", company)[0]
        company = re.sub(r"\s+\d{1,2}\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*\s*$", "", company, flags=re.I).strip() or comp_raw
        posted_hours = None
        if m := re.search(r"(\d{1,2})\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*\s*$", comp_raw, re.I):
            now = datetime.now()
            d = datetime(now.year, _MONTHS[m[2].lower()[:3]], int(m[1]))
            if d > now:
                d = d.replace(year=now.year - 1)
            posted_hours = max(0.0, (now - d).total_seconds() / 3600)
        exp_text, sal_text = _text(_first(card, "card_nvite_exp")), _text(_first(card, "card_nvite_sal"))
        emin, emax = parse_experience(exp_text)
        smin, smax = parse_salary(sal_text)
        loc = _text(_first(card, "card_nvite_loc"))
        jid = "nv-" + hashlib.sha1(f"{title}|{company}|{loc}|{exp_text}|{sal_text}".encode()).hexdigest()[:12]
        jobs.append(JobPosting(job_id=jid, url=NVITES_URL, title=title, company=company, location=loc,
                               experience_text=exp_text, exp_min=emin, exp_max=emax, salary_text=sal_text,
                               salary_min_lpa=smin, salary_max_lpa=smax, posted_hours=posted_hours, source="nvite"))
    return jobs


def parse_detail(html: str, job: JobPosting) -> JobPosting:
    """Enrich `job` with the full description / skills from its detail page (in place)."""
    soup = BeautifulSoup(html, "html.parser")
    if desc := _text(_first(soup, "detail_desc")):
        job.description = desc
    if skills := [_text(a) for a in _all(soup, "detail_skills") if _text(a)]:
        job.skills = skills
    if t := _text(_first(soup, "detail_title")):
        job.title = job.title or t
    if c := _text(_first(soup, "detail_company")):
        job.company = job.company or c
    if (e := _text(_first(soup, "detail_exp"))) and not job.experience_text:
        job.experience_text = e
        job.exp_min, job.exp_max = parse_experience(e)
    if (s := _text(_first(soup, "detail_salary"))) and not job.salary_text:
        job.salary_text = s
        job.salary_min_lpa, job.salary_max_lpa = parse_salary(s)
    if (loc := _text(_first(soup, "detail_location"))) and not job.location:
        job.location = loc
    if m := _POSTED_RX.search(soup.get_text(" ", strip=True)):  # detail page is more precise than the card
        job.posted_text = m[1]
        job.posted_hours = posted_age_hours(m[1])
    for meta in _all(soup, "detail_meta"):
        m = re.match(r"employment type\s*:?\s*(.+)", _text(meta), re.I)
        if m:
            job.employment_type = m[1]
    return job


def _minimal_search_url(url: str) -> str:
    """Same search without the optional filters that can upset Naukri's frontend (sort, jobAge, salary)."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    parts = urlsplit(url)
    keep = [(k, v) for k, v in parse_qsl(parts.query) if k in ("k", "l", "experience")]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(keep), ""))


def build_search_url(keyword: str, location: str, cfg: SearchCfg, data: ProfileData, page_no: int = 1) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", keyword.lower()).strip("-")
    path = f"{slug}-jobs" + (f"-in-{re.sub(r'[^a-z0-9]+', '-', location.lower()).strip('-')}" if location else "")
    if page_no > 1:
        path += f"-{page_no}"
    exp = cfg.experience_max if cfg.experience_max is not None else data.total_experience_years
    # sort=f is Naukri's "Date" sort (menu ids: filter-sort-r = Relevance, filter-sort-f = Date). NOTE: the old
    # sort=1 made Naukri's frontend crash with "Oops! Something went wrong" on listing pages.
    params = [f"k={quote_plus(keyword)}", f"experience={int(exp)}", "sort=f"]
    if location:
        params.append(f"l={quote_plus(location)}")
    age_days = 1 if cfg.freshness_hours else cfg.freshness_days
    if age_days:
        params.append(f"jobAge={age_days}")
    if cfg.salary_min_lpa:
        params.append(f"salary={int(cfg.salary_min_lpa)}")
    return f"{BASE}/{path}?" + "&".join(params)


# --------------------------------------------------------------------------- #
# Live fetching
# --------------------------------------------------------------------------- #
class JobSearcher:
    def __init__(self, browser_cfg: BrowserCfg) -> None:
        self.bc = browser_cfg

    async def _snapshot_cards(self, page: Page, url: str, source: str) -> list[JobPosting]:
        from app.naukri.browser import set_stage
        set_stage(f"search:listing {source}")
        # If Naukri still shows its error screen, goto() retries with the optional filters stripped (sort/jobAge/salary).
        await goto(page, url, self.bc, alt_urls=(_minimal_search_url(url),))
        await exists(page, "card", 8000)  # wait for results to render
        await page.mouse.wheel(0, 1500)  # trigger lazy content
        await human_pause(self.bc)
        return parse_cards(await page.content(), source)

    async def fetch_listings(self, page: Page, cfg: SearchCfg, data: ProfileData) -> list[JobPosting]:
        per_kw: list[list[JobPosting]] = []
        locations = cfg.locations or [x for x in [data.location, *data.preferred_locations] if x][:1]
        keywords = list(dict.fromkeys(t for t in (clean_job_title(k) for k in (cfg.keywords or [data.current_role, *data.target_roles])) if t))  # never search listing text
        if not keywords:
            raise AgentError("no job titles to search for: add 'Job titles / keywords' to this user's preferences (or upload a CV that lists a role)")
        if not locations:
            locations = [""]  # Naukri then searches all of India
        for kw in keywords:
            bucket: dict[str, JobPosting] = {}
            for loc in locations:
                for pg in range(1, cfg.results_pages + 1):
                    url = build_search_url(kw, loc, cfg, data, pg)
                    try:
                        for j in await self._snapshot_cards(page, url, "search"):
                            bucket.setdefault(j.job_id, j)
                    except Exception as e:  # noqa: BLE001 - a bad keyword page must not abort the run
                        if type(e).__name__ == "BlockedError":
                            raise
                        log.warning("search page failed (%s): %s", url, e)
                    await human_pause(self.bc, 1.5)
            per_kw.append(list(bucket.values()))
        # Round-robin across keywords so the per-run evaluation cap cannot be used up by the first keyword alone.
        found: dict[str, JobPosting] = {}
        for i in range(max((len(b) for b in per_kw), default=0)):
            for b in per_kw:
                if i < len(b):
                    found.setdefault(b[i].job_id, b[i])
        if cfg.use_recommended:
            try:
                for j in await self._snapshot_cards(page, RECOMMENDED_URL, "recommended"):
                    found.setdefault(j.job_id, j)
            except Exception as e:  # noqa: BLE001
                if type(e).__name__ == "BlockedError":
                    raise
                log.warning("recommended jobs failed: %s", e)
        log.info("listings fetched", extra={"ctx": {"count": len(found)}})
        return list(found.values())

    async def fetch_early_access(self, page: Page) -> list[JobPosting]:
        await goto(page, EARLY_ACCESS_URL, self.bc)
        await exists(page, "early_card_live", 10000)
        for _ in range(8):  # list is lazy-loaded: scroll to the bottom a few times
            await page.mouse.wheel(0, 2500)
            await human_pause(self.bc, 0.6)
        jobs = parse_early_cards(await page.content())
        log.info("early-access roles fetched", extra={"ctx": {"count": len(jobs)}})
        return jobs

    async def fetch_nvites(self, page: Page) -> list[JobPosting]:
        await goto(page, NVITES_URL, self.bc)
        await exists(page, "nvite_card_live", 10000)
        for _ in range(4):
            await page.mouse.wheel(0, 2000)
            await human_pause(self.bc, 0.5)
        jobs = parse_nvites(await page.content())
        log.info("NVites fetched", extra={"ctx": {"count": len(jobs)}})
        return jobs

    async def fetch_details(self, page: Page, job: JobPosting) -> JobPosting:
        from app.naukri.browser import set_stage
        set_stage(f"search:detail {job.title[:40]}")
        await goto(page, job.url, self.bc, alt_urls=(job.raw_url,))
        await exists(page, "apply_button", 4000)
        parse_detail(await page.content(), job)
        job.external_apply = await exists(page, "apply_external_button") and not await exists(page, "apply_button")
        job.already_applied = await exists(page, "already_applied")
        return job
