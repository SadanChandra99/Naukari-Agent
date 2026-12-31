"""Playwright session management + human-like interaction helpers."""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import random
import time
from pathlib import Path

from playwright.async_api import Locator, Page, async_playwright

from app.config import BrowserCfg, ProfileCfg, Settings
from app.errors import BlockedError, BrowserUnavailable, PageLoadError
from app.naukri.cdp_wake import reset_contexts, wake_chrome
from app.naukri.selectors import sel
from app.util import human_sleep

log = logging.getLogger(__name__)

DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36")

# Light, sensible stealth: remove the most obvious automation tells. Not a CAPTCHA bypass.
STEALTH_JS = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'languages', {get: () => ['en-IN', 'en-US', 'en']});
window.chrome = window.chrome || {runtime: {}};
"""


async def launch_browser(pw, *, headless: bool, args: list[str], slow_mo: int = 0, remote_url: str | None = None):  # noqa: ANN001, ANN201
    """Start / attach to the browser. Any failure becomes BrowserUnavailable (a setup problem, never counted as a site block)."""
    try:
        return await _launch_browser(pw, headless=headless, args=args, slow_mo=slow_mo, remote_url=remote_url)
    except BrowserUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        raise BrowserUnavailable(f"the browser could not be started: {str(e).split('Call log')[0].strip()[:300]}") from e


async def _launch_browser(pw, *, headless: bool, args: list[str], slow_mo: int = 0, remote_url: str | None = None):  # noqa: ANN001, ANN201
    """Start Chromium here, or - when `browser.remote_url` is set (NA_BROWSER__REMOTE_URL) - drive a Chromium window on the user's own
    computer through a Playwright browser server (the backend can then run in a container and still show the real window on the desktop).
    Files the agent uploads (the resume) are streamed to that computer by Playwright, so the container's paths work unchanged."""
    url = os.environ.get("NA_BROWSER__REMOTE_URL", "") if remote_url is None else remote_url
    if not url:
        return await pw.chromium.launch(headless=headless, slow_mo=slow_mo, args=args)
    if url.startswith(("http://", "https://")):  # the user's own Chromium started with --remote-debugging-port (Docker Hub image flow)
        return await _connect_cdp(pw, url)
    opts = {"headless": headless, "slowMo": slow_mo, "args": [a for a in args if a != "--no-sandbox"]}  # a sandbox flag is only for containers
    return await pw.chromium.connect(url, headers={"x-playwright-launch-options": json.dumps(opts)}, timeout=30000)


def cdp_target(url: str) -> str:
    """Chromium refuses DevTools requests whose Host header is a name other than localhost, so a name like host.docker.internal is
    resolved to its IP first."""
    import socket
    from urllib.parse import urlsplit

    u = urlsplit(url)
    host = u.hostname or "localhost"
    try:
        ip = socket.gethostbyname(host)
    except OSError:
        ip = host
    return f"{u.scheme}://{ip}:{u.port or 9222}"


BROWSER_FAULT_MARKERS = ("target page, context or browser has been closed", "target closed", "browser has been closed", "browser closed",
                         "connection closed", "has disconnected", "browser has disconnected", "context management is not supported",
                         "websocket error", "econnrefused", "econnreset", "page crashed", "browser crashed")


def is_browser_fault(e: BaseException) -> bool:
    """A browser that died, was closed under us, lost its connection or is in a broken state: the browser's fault, never the site's."""
    msg = str(e).lower()
    return isinstance(e, (BrowserUnavailable, ConnectionError)) or (type(e).__module__.startswith("playwright") and any(m in msg for m in BROWSER_FAULT_MARKERS))


async def probe_browser(pw, target: str) -> tuple[bool, str]:  # noqa: ANN001
    """A real attach + a throw-away context, exactly what a run does first. (True, "") when the browser is healthy."""
    try:
        b = await pw.chromium.connect_over_cdp(target, timeout=15000)
    except Exception as e:  # noqa: BLE001
        return False, str(e).split("Call log")[0].strip()[:200]
    try:
        ctx = await b.new_context()
        await ctx.close()
        return True, ""
    except Exception as e:  # noqa: BLE001
        return False, str(e).split("Call log")[0].strip()[:200]
    finally:
        with contextlib.suppress(Exception):
            await b.close()


async def heal_browser(remote_url: str, wait_seconds: float = 90.0, interval: float = 5.0) -> tuple[bool, str]:
    """Clean and revive the browser the agent drives: remove contexts left behind by earlier runs, wake it up if it answers with an error,
    then wait (up to `wait_seconds`) until a real attach works. A browser the agent starts itself per run needs no healing."""
    if not remote_url.startswith(("http://", "https://")):
        return True, ""
    target = cdp_target(remote_url)
    deadline = time.monotonic() + wait_seconds
    err = "no answer"
    async with async_playwright() as pw:
        while True:
            removed = await reset_contexts(target)
            if removed > 0:
                log.warning("browser cleanup: removed %d leftover browser context(s)", removed)
            ok, err = await probe_browser(pw, target)
            if not ok and "context management is not supported" in err:
                await wake_chrome(target)
                ok, err = await probe_browser(pw, target)
            if ok:
                return True, ""
            if time.monotonic() + interval > deadline:
                return False, err
            await asyncio.sleep(interval)


async def _connect_cdp(pw, url: str):  # noqa: ANN001, ANN201
    """Attach to Chromium running on the user's computer."""
    target = cdp_target(url)
    last: Exception | None = None
    for attempt in range(3):  # Chrome occasionally rejects the first attach right after it starts or after another client disconnected
        try:
            return await pw.chromium.connect_over_cdp(target, timeout=30000)
        except Exception as e:  # noqa: BLE001
            last = e
            if "context management is not supported" in str(e):  # Chrome woke up half-way: one throw-away context brings it back
                healed = await wake_chrome(target)
                log.warning("the browser refused the attach (%s); wake-up %s", str(e).splitlines()[0][:80], "sent" if healed else "failed")
            await asyncio.sleep(2 * (attempt + 1))
    raise BrowserUnavailable(f"cannot reach the browser on your computer at {url} ({last}). Start Chromium with --remote-debugging-port=9222 --enable-automation "
                       "and --user-data-dir=<a folder> first (start-chromium.command / start-chromium.bat). If it is already running, quit it completely and start it again.") from last


class NaukriSession:
    """One browser + context per profile run; cookies persisted in data/sessions/<profile>/state.json."""

    def __init__(self, settings: Settings, profile: ProfileCfg) -> None:
        self.settings, self.profile, self.cfg = settings, profile, settings.browser
        self.state_path = settings.session_dir(profile) / "state.json"
        self.page: Page = None  # type: ignore[assignment]

    async def __aenter__(self) -> "NaukriSession":
        self._pw = await async_playwright().start()
        args = ["--disable-blink-features=AutomationControlled", "--disable-dev-shm-usage"]
        if self.settings.app_env == "cloud" or os.environ.get("CONTAINER") == "1":
            args.append("--no-sandbox")
        try:
            self.browser = await launch_browser(self._pw, headless=self.cfg.headless, slow_mo=self.cfg.slow_mo_ms, args=args, remote_url=self.cfg.remote_url)
        except BaseException:
            await self._pw.stop()  # no browser: do not leave the Playwright driver process behind
            raise
        self.context = await self.browser.new_context(
            storage_state=str(self.state_path) if self.state_path.exists() else None,
            user_agent=self.cfg.user_agent or DEFAULT_UA,
            viewport={"width": self.cfg.viewport_width, "height": self.cfg.viewport_height},
            locale=self.cfg.locale,
            timezone_id=self.cfg.timezone_id,
        )
        await self.context.add_init_script(STEALTH_JS)
        self.context.set_default_navigation_timeout(self.cfg.navigation_timeout_ms)
        self.context.set_default_timeout(15000)
        self.page = await self.context.new_page()
        self._net: list[tuple] = []  # rolling buffer of recent failing requests, for diagnosing 'Oops' screens
        self.context.on("response", lambda r: self._net.append((r.status, r.request.method, r.url.split("?")[0][-80:]))
                        if r.status >= 400 and "naukri" in r.url else None)
        self.context.on("requestfailed", lambda r: self._net.append(("FAILED", r.method, r.url.split("?")[0][-80:]))
                        if "naukri" in r.url else None)
        self.stage = {"now": "startup"}
        _stage_holder.set(self.stage)
        self._watch = asyncio.create_task(self._watchdog())
        return self

    async def _watchdog(self) -> None:
        """Every 2s: if any tab shows Naukri's error screen, log URL + stage + failing requests and keep a screenshot
        in data/debug/ (rate-limited). Pure observation; recovery happens in goto()/the apply flow."""
        last = 0.0
        while True:
            await asyncio.sleep(2)
            try:
                for pg in list(self.context.pages):
                    if pg.is_closed() or not await page_has_error(pg):
                        continue
                    if time.monotonic() - last < 10:
                        continue
                    last = time.monotonic()
                    shot = Path(self.settings.storage.data_dir) / "debug" / f"oops-{int(time.time())}.png"
                    shot.parent.mkdir(parents=True, exist_ok=True)
                    await pg.screenshot(path=str(shot))
                    log.warning("OOPS screen detected", extra={"ctx": {
                        "stage": self.stage["now"], "url": pg.url[:160], "screenshot": str(shot),
                        "failing_requests": self._net[-6:]}})
            except Exception:  # noqa: BLE001 - never let diagnostics crash a run
                continue

    async def save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        await self.context.storage_state(path=str(self.state_path))
        try:
            os.chmod(self.state_path, 0o600)  # cookies are credentials
        except OSError:
            pass

    async def __aexit__(self, *exc: object) -> None:
        self._watch.cancel()
        try:
            if self.page and not self.page.is_closed():
                await self.save_state()
        except Exception as e:  # noqa: BLE001
            log.warning("could not save session state: %s", type(e).__name__)
        # The browser may already be gone (its window was closed, it crashed, the run was stopped): closing it again must never fail the run.
        for step in (self.context.close, self.browser.close, self._pw.stop):
            try:
                await asyncio.wait_for(step(), timeout=8)  # a vanished browser must not hang the shutdown
            except Exception as e:  # noqa: BLE001
                log.info("browser cleanup: %s", str(e)[:90] or type(e).__name__)


# --------------------------------------------------------------------------- #
# Helpers (all take selector *keys* from selectors.py)
# --------------------------------------------------------------------------- #
async def find(page: Page, key: str, timeout_ms: int = 0, visible: bool = True) -> Locator | None:
    """First matching (visible) element among the key's fallback selectors, polling until timeout.

    Scans every match of each selector, not just the first: pages contain hidden duplicates
    (e.g. a hidden 'Save' button in another modal) that must not shadow the visible one.
    """
    deadline = time.monotonic() + timeout_ms / 1000
    while True:
        for s in sel(key):
            try:
                locs = page.locator(s)
                n = min(await locs.count(), 12)
                for i in range(n):
                    loc = locs.nth(i)
                    if not visible or await loc.is_visible():
                        return loc
            except Exception:  # noqa: BLE001 - bad selector syntax / detached element: try the next one
                continue
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.25)


async def exists(page: Page, key: str, timeout_ms: int = 0) -> bool:
    return await find(page, key, timeout_ms) is not None


async def find_all(page: Page, key: str) -> list[Locator]:
    """All visible elements for the first selector in the key that yields any."""
    for s in sel(key):
        try:
            locs = page.locator(s)
            n = await locs.count()
            if n:
                return [locs.nth(i) for i in range(n) if await locs.nth(i).is_visible()]
        except Exception:  # noqa: BLE001
            continue
    return []


async def human_pause(cfg: BrowserCfg, factor: float = 1.0) -> None:
    await human_sleep(cfg.delay_min_seconds * factor, cfg.delay_max_seconds * factor)


async def human_click(cfg: BrowserCfg, loc: Locator) -> None:
    await loc.scroll_into_view_if_needed()
    await human_sleep(0.2, 0.7)
    await loc.click(delay=random.randint(30, 120))
    await human_pause(cfg, 0.5)


async def human_type(cfg: BrowserCfg, loc: Locator, text: str, clear: bool = True) -> None:
    await loc.click()
    if clear:
        await loc.press("Control+A")
        await loc.press("Delete")
    if len(text) <= 60:
        await loc.press_sequentially(text, delay=random.randint(35, 110))
    else:  # long text: per-key typing would exceed the action timeout; fill() in one go, then a small human pause
        await loc.fill(text)
    await human_pause(cfg, 0.4)


_ERR_RX = r"Oops!? Something went wrong|There was an error loading the page"
# What this run is doing right now (shown in diagnostics). Per-run: each NaukriSession installs its own holder in the
# current asyncio task's context, so parallel profile runs never overwrite each other's stage.
_stage_holder: contextvars.ContextVar[dict | None] = contextvars.ContextVar("naukri_stage", default=None)


def set_stage(name: str) -> None:
    holder = _stage_holder.get()
    if holder is None:
        holder = {"now": name}
        _stage_holder.set(holder)
    holder["now"] = name
    try:  # the dashboard's "Right now" line follows the stages (observability only: must never affect a run)
        from app.runtime.activity import TRACKER
        TRACKER.from_stage(name)
    except Exception:  # noqa: BLE001
        pass


async def page_has_error(page: Page) -> bool:
    """True when Naukri is showing its 'Oops! Something went wrong / error loading the page' screen.

    Looks for a VISIBLE element carrying the message (header/footer text around it doesn't matter, and a job
    description that happens to contain the words is hidden/irrelevant to this exact phrase)."""
    try:
        return await page.locator(f"text=/{_ERR_RX}/i").first.is_visible()
    except Exception:  # noqa: BLE001
        return False


async def _load(page: Page, url: str) -> None:
    resp = await page.goto(url, wait_until="domcontentloaded")
    if resp is not None and resp.status in (403, 429):
        raise BlockedError(f"HTTP {resp.status} from {url.split('?')[0]}")
    if "access denied" in (await page.title()).lower():
        raise BlockedError("Naukri served an access-denied page")


async def goto(page: Page, url: str, cfg: BrowserCfg, alt_urls: tuple[str, ...] = (), reloads: int = 3) -> None:
    """Navigate robustly.

    * 403/429/'access denied' -> BlockedError (trips the circuit breaker; never retried here).
    * 'Oops! Something went wrong' -> reload with exponential backoff (up to `reloads`), then try each alternate
      URL, then one 'warm-up' (open naukri.com first, then the page again). Raises PageLoadError if all fail.
    """
    candidates = [url, *[u for u in alt_urls if u and u != url]]
    for ci, cand in enumerate(candidates):
        await _load(page, cand)
        for attempt in range(reloads + 1):
            if await exists(page, "access_denied"):
                raise BlockedError("Naukri served an access-denied page")
            await asyncio.sleep(1.5)  # the SPA renders (or fails) AFTER domcontentloaded: give it a moment
            if not await page_has_error(page):
                await human_pause(cfg)
                return
            if attempt == reloads:
                break
            delay = min(30.0, 2.0 * 2 ** attempt) * random.uniform(0.8, 1.3)
            log.warning("Naukri error page at %s; reload %d/%d in %.1fs", cand.split("?")[0][-70:], attempt + 1,
                        reloads, delay)
            await asyncio.sleep(delay)
            await page.reload(wait_until="domcontentloaded")
        log.warning("page still failing after reloads (candidate %d/%d)", ci + 1, len(candidates))

    log.warning("trying warm-up: open naukri.com then retry %s", url.split("?")[0][-70:])
    await _load(page, "https://www.naukri.com/")
    await human_pause(cfg, 2)
    await _load(page, url)
    await human_pause(cfg)
    if await page_has_error(page):
        raise PageLoadError(f"page failed to load after reloads, alternates and warm-up: {url.split('?')[0]}")


def ensure_dir(p: Path) -> Path:
    p.mkdir(parents=True, exist_ok=True)
    return p
