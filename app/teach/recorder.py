"""Teach mode: the user shows the agent how to fill an external application once; the agent learns it.

A visible browser opens the company application page. The user fills it in as normal and clicks the floating "Done teaching" button. We record
(a) each question the user answered and what they answered -> saved as the user's own `custom_answers` (these always win, on every site that asks
the same question), and (b) the buttons they clicked before the form appeared (e.g. "Apply now") -> a per-site playbook replayed next time.
Passwords, one-time codes, card / government ids and CAPTCHAs are never recorded. Nothing is submitted by the recorder itself."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from playwright.async_api import BrowserContext, Page, async_playwright

from app.naukri.browser import launch_browser

log = logging.getLogger(__name__)

SENSITIVE = re.compile(r"pass(word|code)?|otp|one.?time|verification|\bpin\b|cvv|card|ssn|social security|aadhaar|aadhar|\bpan\b|passport|captcha|"
                       r"secret|token|security (code|answer)|date of birth|\bdob\b|bank|account number|ifsc", re.I)
ENTRY_CLICK = re.compile(r"^(apply|apply now|apply for (this )?job|apply online|i.?m interested|start( application)?|continue|next|get started|"
                         r"apply manually|apply with .*|autofill with resume|use my last application|let.?s go)$", re.I)

RECORDER_JS = r"""
(() => {
  if (window.__teachInstalled) return; window.__teachInstalled = true;
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const label = e => {
    const id = e.id && document.querySelector('label[for="' + CSS.escape(e.id) + '"]'); if (id && clean(id.innerText)) return clean(id.innerText);
    if (e.getAttribute('aria-label')) return clean(e.getAttribute('aria-label'));
    const lb = e.getAttribute('aria-labelledby');
    if (lb) { const t = lb.split(' ').map(i => document.getElementById(i)?.innerText || '').join(' '); if (clean(t)) return clean(t); }
    const w = e.closest('label'); if (w && e.type !== 'radio' && e.type !== 'checkbox') return clean(w.innerText);
    const fs = e.closest('fieldset'); const lg = fs && fs.querySelector('legend'); if (lg) return clean(lg.innerText);
    let p = e.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) { const l = p.querySelector('label, legend, [class*=label], [class*=question]'); if (l && !l.contains(e) && clean(l.innerText)) return clean(l.innerText); }
    return clean(e.placeholder || e.name);
  };
  const send = o => { try { window.__teachEvent(JSON.stringify(o)); } catch (_) {} };
  document.addEventListener('change', ev => {
    const e = ev.target; if (!e || !e.tagName) return;
    const t = (e.type || e.tagName).toLowerCase();
    if (!['INPUT', 'SELECT', 'TEXTAREA'].includes(e.tagName) || ['password', 'file', 'hidden'].includes(t)) return;
    let value = e.value;
    if (e.tagName === 'SELECT') value = clean(e.options[e.selectedIndex]?.text || '');
    if (t === 'radio') { const w = e.closest('label'); const sib = e.parentElement && clean(e.parentElement.innerText); value = clean((w && w.innerText) || (e.id && document.querySelector('label[for="' + CSS.escape(e.id) + '"]')?.innerText) || sib || e.value); }
    if (t === 'checkbox') value = e.checked ? 'Yes' : 'No';
    send({k: 'field', label: label(e), value, type: t, name: e.name || '', ac: e.getAttribute('autocomplete') || ''});
  }, true);
  document.addEventListener('click', ev => {
    const b = ev.target && ev.target.closest && ev.target.closest('button, a, [role=button], input[type=submit], input[type=button]'); if (!b) return;
    const text = clean(b.innerText || b.value || b.getAttribute('aria-label') || ''); if (text && text.length <= 40) send({k: 'click', text});
  }, true);
  const bar = document.createElement('div');
  bar.style.cssText = 'position:fixed;z-index:2147483647;right:16px;bottom:16px;background:#111;color:#fff;padding:10px 14px;border-radius:8px;font:14px system-ui;box-shadow:0 2px 12px #0006';
  bar.innerHTML = 'Teaching the agent &middot; fill the form as you normally would &nbsp;<button style="background:#16a34a;color:#fff;border:0;border-radius:6px;padding:6px 10px;cursor:pointer">Done teaching</button>';
  bar.querySelector('button').onclick = ev => { ev.stopPropagation(); send({k: 'done'}); bar.textContent = 'Saved - you can close this window.'; };
  const mount = () => { const r = document.body || document.documentElement; if (r && !bar.isConnected) r.appendChild(bar); };
  mount(); setInterval(mount, 700);  // single-page sites replace the whole body: put the button back
})();
"""


def host_of(url: str) -> str:
    h = (urlparse(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def lessons_from(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Turn raw events into answers (last value per question) and entry clicks (the buttons pressed before the first field was touched)."""
    answers: dict[str, str] = {}
    entry: list[str] = []
    seen_field = False
    skipped = 0
    for ev in events:
        if ev.get("k") == "click" and not seen_field:
            t = (ev.get("text") or "").strip()
            if ENTRY_CLICK.match(t) and t not in entry:
                entry.append(t)
        elif ev.get("k") == "field":
            seen_field = True
            label, value = re.sub(r"\s*\*\s*$", "", (ev.get("label") or "").strip()), (ev.get("value") or "").strip()
            if not label or not value or len(label) > 200 or SENSITIVE.search(label) or SENSITIVE.search(ev.get("name") or "") \
                    or "cc-" in (ev.get("ac") or ""):
                skipped += 1
                continue
            if OPAQUE_ID.match(value):
                skipped += 1
                continue
            answers[label] = value
    return {"answers": answers, "entry_clicks": entry, "skipped_private": skipped}


# Facts about the PERSON that mean the same on every site: saved globally. Everything else (generic labels like "Company", "City", "Degree",
# "No", or a site's own custom questions) is saved for that site only, so one site's answer never leaks into another site's different question.
GLOBAL_OK = re.compile(r"first.?name|last.?name|family name|given name|full name|e-?mail|phone|mobile|linkedin|github|portfolio|notice|current (ctc|salary|compensation)|"
                       r"expected (ctc|salary|compensation)|cost to company|relocat|authori[sz]ed to work|sponsorship|years of experience|total experience", re.I)
OPAQUE_ID = re.compile(r"^[0-9a-f]{20,}$", re.I)  # a widget's internal option id (e.g. Workday), not something to type or pick by text


def norm_label(label: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[\s*:]+$", "", label or "")).strip().lower()


def match_regex(label: str) -> str:
    return "^\\s*" + re.escape(label.strip()) + "\\s*\\*?\\s*$"


# ---- playbooks: {host: {"entry_clicks": [...]}}, one file in the user's own folder ------------------------------------------------- #
def playbook_path(folder: str | Path) -> Path:
    return Path(folder) / "site_playbook.json"


def load_playbook(folder: str | Path) -> dict[str, dict]:
    try:
        return json.loads(playbook_path(folder).read_text())
    except (OSError, ValueError):
        return {}


def save_playbook(folder: str | Path, host: str, entry_clicks: list[str], answers: dict[str, str] | None = None) -> None:
    """Remember for `host`: the buttons that open the form, and this site's own answers (label -> answer)."""
    if not host or not (entry_clicks or answers):
        return
    book = load_playbook(folder)
    site = book.setdefault(host, {})
    if entry_clicks:
        site["entry_clicks"] = entry_clicks
    if answers:
        site["answers"] = {**site.get("answers", {}), **{norm_label(k): v for k, v in answers.items()}}
    playbook_path(folder).write_text(json.dumps(book, indent=1))


# ---- the session ------------------------------------------------------------------------------------------------------------------- #
async def record(url: str, state_path: str | None, notify: Callable[[str], None], timeout_s: int = 1200) -> tuple[list[dict], str]:
    """Open `url` visibly, record until 'Done teaching' (or the window is closed / timeout). Returns (events, final host)."""
    events: list[dict] = []
    done = asyncio.Event()
    last = {"url": url}

    def on_event(_src: Any, payload: str) -> None:
        try:
            ev = json.loads(payload)
        except ValueError:
            return
        if ev.get("k") == "done":
            done.set()
        else:
            events.append(ev)

    async with async_playwright() as pw:
        browser = await launch_browser(pw, headless=False, args=["--disable-blink-features=AutomationControlled"])
        ctx: BrowserContext = await browser.new_context(storage_state=state_path if state_path and Path(state_path).exists() else None, viewport=None)
        await ctx.expose_binding("__teachEvent", on_event)
        await ctx.add_init_script(RECORDER_JS)

        def watch(pg: Page) -> None:
            pg.on("framenavigated", lambda fr: last.update(url=fr.url) if fr == pg.main_frame and fr.url.startswith("http") else None)
            pg.on("close", lambda _=None: done.set() if not ctx.pages else None)
        ctx.on("page", watch)
        page = await ctx.new_page()
        watch(page)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:  # noqa: BLE001 - the user can still navigate by hand
            notify(f"could not open the page by itself ({type(e).__name__}); open the job in this window yourself")
        notify("A browser window opened: fill the application as you normally would, then click 'Done teaching'.")
        try:
            await asyncio.wait_for(done.wait(), timeout_s)
        except asyncio.TimeoutError:
            notify("Teach mode timed out; saving what was recorded so far.")
        host = host_of(last["url"])
        await browser.close()
    return events, host
