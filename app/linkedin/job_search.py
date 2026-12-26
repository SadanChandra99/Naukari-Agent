"""LinkedIn job discovery: build search URLs from the user's own titles/cities, parse result cards and detail pages."""
from __future__ import annotations

import asyncio
import logging
import random
import re
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup, Tag
from playwright.async_api import Page

from app.config import BrowserCfg, ProfileData, SearchCfg
from app.jobs import JobPosting
from app.linkedin import selectors as _sel  # noqa: F401
from app.linkedin.guard import li_open_card
from app.linkedin.session import dump_debug, li_goto
from app.naukri.browser import find
from app.naukri.job_search import _all, _first, _text, posted_age_hours
from app.util import clean_job_title
from app.errors import AgentError

log = logging.getLogger(__name__)
BASE = "https://www.linkedin.com"
WORK_MODE_CODE = {"on-site": "1", "onsite": "1", "remote": "2", "hybrid": "3"}
LEVEL_CODE = {"internship": "1", "entry": "2", "associate": "3", "mid-senior": "4", "director": "5", "executive": "6"}


def li_job_id(raw: str) -> str:
    """Namespaced id 'li:<number>' so a LinkedIn job never collides with a Naukri job id."""
    m = re.search(r"(\d{6,})", raw)
    return f"li:{m.group(1)}" if m else "li:" + re.sub(r"\W+", "_", raw)[-40:]


def posted_hours(text: str) -> float | None:
    """'2 hours ago', 'Reposted 3 days ago', '1 week ago', '2 months ago'."""
    t = text.lower()
    if m := re.search(r"(\d+)\s*month", t):
        return float(m[1]) * 24 * 30
    return posted_age_hours(t)


def experience_levels(years: float) -> list[str]:
    """Seniority codes to search when the user did not choose any: derived from their own years of experience."""
    if years < 1:
        return ["internship", "entry"]
    if years < 3:
        return ["entry", "associate"]
    if years < 8:
        return ["associate", "mid-senior"]
    if years < 12:
        return ["mid-senior", "director"]
    return ["director", "executive"]


def time_filter(days: int | None, hours: int | None = None) -> str:
    """LinkedIn only offers 24h / week / month windows; the matcher's freshness filter then trims precisely."""
    if hours or (days is not None and days <= 1):
        return "r86400"
    if days is not None and days <= 7:
        return "r604800"
    return "r2592000"


def job_page_url(job: JobPosting) -> str:
    """Where a job's detail (and its Apply button) is read: the SEARCH page with this job selected (its right-hand pane), exactly the address LinkedIn
    builds when you click a card. The bare '?currentJobId=' form only shows the Jobs home banner, with no pane."""
    if "currentJobId=" in (job.raw_url or ""):
        return job.raw_url
    return f"{BASE}/jobs/search-results/?currentJobId={job.job_id.split(':', 1)[-1]}&keywords={quote_plus(job.title or 'jobs')}"  # jobs saved before raw_url existed


def build_search_url(keyword: str, location: str, cfg: SearchCfg, data: ProfileData, page_no: int = 1, days: int | None = None, geo_id: str = "") -> str:
    params = [f"keywords={quote_plus(keyword)}", "sortBy=DD", f"f_TPR={time_filter(days if days is not None else cfg.freshness_days, cfg.freshness_hours)}"]
    if geo_id:  # the current interface only honours LinkedIn's numeric place id; a bare "location=Hyderabad" is dropped and the account's default (e.g. United States) is used
        params.append(f"geoId={geo_id}")
    if location:
        params.append(f"location={quote_plus(location)}")
    if cfg.li_easy_apply and not cfg.li_external_apply:
        params.append("f_AL=true")  # Easy Apply only
    modes = [WORK_MODE_CODE[w.lower()] for w in cfg.li_work_modes if w.lower() in WORK_MODE_CODE]
    if modes:
        params.append("f_WT=" + ",".join(dict.fromkeys(modes)))
    levels = cfg.li_experience_levels or experience_levels(data.total_experience_years)
    codes = [LEVEL_CODE[x.lower()] for x in levels if x.lower() in LEVEL_CODE]
    if codes:
        params.append("f_E=" + ",".join(dict.fromkeys(codes)))
    if page_no > 1:
        params.append(f"start={25 * (page_no - 1)}")
    return f"{BASE}/jobs/search/?" + "&".join(params)


def li_search_terms(cfg: SearchCfg, data: ProfileData) -> tuple[list[str], list[str]]:
    keywords = list(dict.fromkeys(t for t in (clean_job_title(k) for k in (cfg.li_keywords or cfg.keywords or [data.current_role, *data.target_roles])) if t))
    locations = list(dict.fromkeys(x for x in (cfg.li_locations or cfg.locations or [data.location, *data.preferred_locations][:1]) if x))
    return keywords, locations


# --------------------------------------------------------------------------- #
# Parsing (pure; HTML snapshots)
# --------------------------------------------------------------------------- #
CARD_KEY = re.compile(r"^job-card-component-ref-(\d+)$")
DISMISS = re.compile(r"^Dismiss (.+) job$")
POSTED_RX = re.compile(r"(?:Reposted\s+|Posted\s+)?(\d+\s+(?:second|minute|hour|day|week|month)s?\s+ago)", re.I)


def _mode(text: str) -> str:
    t = text.lower()
    return "remote" if "remote" in t else "hybrid" if "hybrid" in t else "on-site" if re.search(r"on-?site", t) else ""


def _parse_cards_current(soup: BeautifulSoup) -> list[JobPosting]:
    """LinkedIn's current interface (hashed class names): every card carries componentkey="job-card-component-ref-<id>" and a
    'Dismiss <title> job' button, so neither classes nor links are needed."""
    best: dict[str, Tag] = {}
    for el in soup.find_all(attrs={"componentkey": CARD_KEY}):
        jid = CARD_KEY.match(str(el["componentkey"]))[1]  # type: ignore[index]
        if jid not in best or len(el.get_text()) > len(best[jid].get_text()):
            best[jid] = el
    jobs: list[JobPosting] = []
    for num, el in best.items():
        btn = el.find("button", attrs={"aria-label": DISMISS})
        title = DISMISS.match(str(btn["aria-label"]))[1] if btn else ""  # type: ignore[index]
        if not title:
            title = next((_text(sp).replace("(Verified job)", "").strip() for sp in el.find_all("span") if _text(sp)), "")
        ps = [_text(p) for p in el.find_all("p") if _text(p) and not _text(p).startswith("Selected,")]
        ps = [p for p in ps if not (title and title in p) and not re.fullmatch(r"(Viewed|·|Promoted|Be an early applicant)|\d+ (company alum|connection).*", p)]
        text_all = _text(el)
        posted_m = POSTED_RX.search(text_all)
        jobs.append(JobPosting(
            job_id=f"li:{num}", url=f"{BASE}/jobs/view/{num}/", title=title, company=ps[0] if ps else "", location=ps[1] if len(ps) > 1 else "",
            posted_text=posted_m[1] if posted_m else "", posted_hours=posted_hours(posted_m[1]) if posted_m else None, work_mode=_mode(ps[1] if len(ps) > 1 else ""),
            platform="linkedin", source="linkedin_search", apply_type="easy_apply" if re.search(r"Easy Apply", text_all) else "",
            already_applied=bool(re.search(r"\bApplied\b", text_all))))
    return jobs


def parse_cards(html: str) -> list[JobPosting]:
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "svg", "noscript"]):
        t.decompose()
    if jobs := _parse_cards_current(soup):
        return jobs
    jobs = []  # older interface (and the logged-out pages): data-* attributes + class names
    for card in _all(soup, "li_card"):
        raw = card.get("data-occludable-job-id") or card.get("data-job-id") or ""
        link = _first(card, "li_card_title")
        href = str(link.get("href")) if link and link.get("href") else ""
        if not raw:
            m = re.search(r"jobPosting:(\d+)", str(card.get("data-entity-urn") or "")) or re.search(r"/jobs/view/(?:[^/]*-)?(\d+)", href)
            raw = m.group(1) if m else ""
        if not raw or not (_text(link) or href):
            continue
        jid = li_job_id(str(raw))
        num = jid.split(":", 1)[1]
        posted = _text(_first(card, "li_card_posted"))
        text_all = _text(card)
        jobs.append(JobPosting(
            job_id=jid, url=f"{BASE}/jobs/view/{num}/", raw_url=urljoin(BASE, href) if href else "", title=_text(link).replace("with verification", "").strip(),
            company=_text(_first(card, "li_card_company")), location=_text(_first(card, "li_card_location")),
            posted_text=posted, posted_hours=posted_hours(posted), platform="linkedin", source="linkedin_search",
            apply_type="easy_apply" if re.search(r"easy apply", text_all, re.I) else "",
            already_applied=bool(_first(card, "li_card_applied") and re.search(r"applied", _text(_first(card, "li_card_applied")), re.I))))
    return jobs


def _apply_kind(label: str) -> str:
    if re.match(r"\s*applied\b", label, re.I):
        return "applied"
    if re.search(r"easy apply", label, re.I):
        return "easy_apply"
    if re.search(r"\bapply\b", label, re.I):
        return "external"
    return ""


def _parse_detail_current(soup: BeautifulSoup, job: JobPosting) -> bool:
    """The right-hand pane of the current interface: title link, 'Company, X' link, header pieces, 'About the job'."""
    num = job.job_id.split(":", 1)[-1]
    tl = soup.find("a", href=re.compile(rf"/jobs/view/{num}"))
    if tl is None:
        return False
    job.title = _text(tl) or job.title
    if comp := soup.find("a", attrs={"aria-label": re.compile(r"^Company, ")}):
        job.company = str(comp["aria-label"])[len("Company, "):].rstrip(". ") or job.company
    hdr = tl
    for _ in range(6):
        hdr = hdr.parent or hdr
        if hdr.find(string=re.compile(r"^\s*(Save|Saved)\s*$")):
            break
    pieces = [p for p in (x.strip() for x in hdr.get_text(" | ", strip=True).split(" | ")) if p]
    if job.title in pieces:
        after = [p for p in pieces[pieces.index(job.title) + 1:] if p != "·"]
        if after and not POSTED_RX.search(after[0]):
            job.location = after[0]
    if m := POSTED_RX.search(" ".join(pieces)):
        job.posted_text = m[1]
        job.posted_hours = posted_hours(m[1]) if job.posted_hours is None else job.posted_hours
    job.work_mode = _mode(" ".join(pieces)) or job.work_mode
    job.employment_type = next((x for x in ("Full-time", "Part-time", "Contract", "Temporary", "Internship") if x in pieces), job.employment_type)
    h2 = soup.find("h2", string=re.compile(r"About the job"))
    if h2 is not None:
        box = h2
        for _ in range(8):
            box = box.parent or box
            if len(box.get_text(" ", strip=True)) > 400:
                break
        job.description = re.sub(r"^About the job\s*", "", box.get_text(" ", strip=True))[:6000]
    kinds = [_apply_kind(f"{e.get_text(' ', strip=True)} {e.get('aria-label') or ''}") for e in hdr.find_all(["a", "button"])]
    if "applied" in kinds:
        job.already_applied = True
    else:
        job.apply_type = "easy_apply" if "easy_apply" in kinds else "external" if "external" in kinds else job.apply_type
    return True


def parse_detail(html: str, job: JobPosting) -> JobPosting:
    """Enrich `job` in place from its own page: description, apply type (Easy Apply vs external), work mode, applied state."""
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "svg", "noscript"]):
        t.decompose()
    if _parse_detail_current(soup, job):
        return job
    if t := _text(_first(soup, "li_detail_title")):  # older interface
        job.title = t
    if c := _text(_first(soup, "li_detail_company")):
        job.company = c
    meta = _text(_first(soup, "li_detail_meta"))
    if meta:
        if not job.location:
            job.location = meta.split("·")[0].strip()
        if m := re.search(r"(?:reposted|posted)?\s*(\d+\s*\w+\s+ago)", meta, re.I):
            job.posted_text = m[1]
            job.posted_hours = job.posted_hours if job.posted_hours is not None else posted_hours(m[1])
    pills = " ".join(_text(p) for p in _all(soup, "li_detail_pills"))
    job.work_mode = _mode(pills + " " + meta) or job.work_mode
    job.description = _text(_first(soup, "li_detail_description")) or job.description
    job.employment_type = next((x for x in ("Full-time", "Part-time", "Contract", "Temporary", "Internship") if x.lower() in pills.lower()), job.employment_type)
    btn = _first(soup, "li_detail_apply")
    if btn is not None:
        kind = _apply_kind((_text(btn) + " " + str(btn.get("aria-label") or "")).strip())
        if kind == "applied":
            job.already_applied = True
        elif kind:
            job.apply_type = kind
    return job


# --------------------------------------------------------------------------- #
# Live fetching
# --------------------------------------------------------------------------- #
GEO_URL = f"{BASE}/jobs-guest/api/typeaheadHits"
CARDS_READY = "[componentkey^='job-card-component-ref-'], li[data-occludable-job-id], div.job-card-container[data-job-id], div.base-card"


class LinkedInSearcher:
    def __init__(self, cfg: BrowserCfg, repo=None) -> None:  # noqa: ANN001 - Repository (kv cache); optional
        self.bc, self.repo = cfg, repo
        self._geo_cache: dict[str, str] = {}

    async def geo_id(self, page: Page, place: str) -> str:
        """LinkedIn's numeric id for a place ('Hyderabad' -> 105556991), via LinkedIn's own public place lookup. Cached (memory + database).
        '' when it cannot be resolved: the search then falls back to the plain text, which the account's default location may override."""
        key = place.strip().lower()
        if not key:
            return ""
        if key in self._geo_cache:
            return self._geo_cache[key]
        if self.repo is not None and (hit := self.repo.kv_get(f"li_geo:{key}")):
            self._geo_cache[key] = hit
            return hit
        gid = ""
        for attempt in range(2):
            try:
                if "linkedin.com" not in page.url:  # the lookup is a same-site request made from a LinkedIn page, like the site's own search box does
                    await li_goto(page, f"{BASE}/jobs/", self.bc)
                hits = await page.evaluate(
                    "async (u) => { const r = await fetch(u, {credentials: 'include'}); if (!r.ok) throw new Error('HTTP ' + r.status); return await r.json(); }",
                    f"{GEO_URL}?origin=jserp&typeaheadType=GEO&query={quote_plus(place)}")
                best = next((h for h in hits if str(h.get("displayName", "")).lower().startswith(key)), hits[0] if hits else None)
                gid = str(best["id"]) if best else ""
                if gid:
                    break
            except Exception as e:  # noqa: BLE001 - LinkedIn answers bursts with an HTML page instead of JSON
                log.info("place lookup for %r failed (%s)", place, type(e).__name__)
            await asyncio.sleep(1.5 * (attempt + 1))
        if gid:
            self._geo_cache[key] = gid
            if self.repo is not None:
                self.repo.kv_set(f"li_geo:{key}", gid)
        else:
            log.warning("could not resolve %r to a LinkedIn place id; results may not be limited to it", place)
        return gid

    async def _snapshot_results(self, page: Page, url: str) -> list[JobPosting]:
        await li_goto(page, url, self.bc)
        try:  # wait for the cards themselves (any interface), not for a container only one of them has
            await page.wait_for_selector(CARDS_READY, timeout=8000, state="attached")
        except Exception:  # noqa: BLE001 - no results (or a changed page): handled below by the empty-page snapshot
            pass
        lst = await find(page, "li_results_list", 0)
        if lst is not None:  # older interface: the list is virtualised, so scroll its container
            for _ in range(6):
                try:
                    await lst.evaluate("e => e.scrollBy(0, e.scrollHeight)")
                except Exception:  # noqa: BLE001
                    break
                await page.wait_for_timeout(700)
        else:
            await page.wait_for_timeout(1500)
        cards = parse_cards(await page.content())
        if not cards:
            await dump_debug(page, "no-cards")  # an empty page is normal for a rare title, but it is also what a markup change looks like
        return cards

    async def fetch_batch(self, page: Page, cfg: SearchCfg, data: ProfileData, keyword: str, location: str, days: int | None = None) -> list[JobPosting]:
        """One title in one city: page 1, and page 2.. only while the previous page was full (25 cards), so a rare title costs one page, not two."""
        gid = await self.geo_id(page, location) if location else ""
        seen: dict[str, JobPosting] = {}
        for pg in range(1, cfg.li_pages + 1):
            search_url = build_search_url(keyword, location, cfg, data, pg, days, gid)
            try:
                cards = await self._snapshot_results(page, search_url)
            except Exception as e:  # noqa: BLE001 - one bad page must not abort the run (blocks are re-raised)
                if type(e).__name__ in ("BlockedError", "ChallengeRequired"):
                    raise
                log.warning("linkedin results page failed: %s", type(e).__name__)
                break
            for j in cards:
                j.raw_url = f"{search_url}&currentJobId={j.job_id.split(':', 1)[-1]}"  # open THIS job inside the same search
                seen.setdefault(j.job_id, j)
            if len(cards) < 20:
                break
        return sorted(seen.values(), key=lambda j: (j.posted_hours if j.posted_hours is not None else 1e9))

    async def fetch_listings(self, page: Page, cfg: SearchCfg, data: ProfileData, days: int | None = None) -> list[JobPosting]:
        keywords, locations = li_search_terms(cfg, data)
        if not keywords:
            raise AgentError("no job titles to search on LinkedIn: add 'LinkedIn job titles' (or the general job titles) in Preferences")
        seen: dict[str, JobPosting] = {}
        for loc in locations or [""]:
            for kw in keywords:
                for j in await self.fetch_batch(page, cfg, data, kw, loc, days):
                    seen.setdefault(j.job_id, j)
        return sorted(seen.values(), key=lambda j: (j.posted_hours if j.posted_hours is not None else 1e9))

    async def enrich(self, page: Page, job: JobPosting) -> JobPosting:
        jid = job.job_id.split(":", 1)[-1]
        opened = "/jobs/search" in page.url and await li_open_card(page, self.bc, jid)  # in place: no new page load
        if opened:
            try:
                await page.wait_for_function(f"location.href.includes('currentJobId={jid}')", timeout=6000)  # the pane switched to this job
                await page.wait_for_selector("h2:has-text('About the job')", timeout=6000)
                await asyncio.sleep(random.uniform(0.8, 1.6) * max(self.bc.delay_max_seconds, 0.01))  # let the pane finish replacing the old job
            except Exception:  # noqa: BLE001
                opened = False
        if not opened:
            await li_goto(page, job_page_url(job), self.bc)
        await find(page, "li_apply_button", 4000)
        parse_detail(await page.content(), job)
        if not job.description and not job.apply_type and not job.already_applied:  # not a job pane at all (banner / still loading / changed page)
            await dump_debug(page, "no-detail")
            raise AgentError(f"LinkedIn job page not recognised for {job.job_id}")
        return job
