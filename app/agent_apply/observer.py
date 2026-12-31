"""What the LLM sees: a compact, indexed snapshot of the page (URL, title, visible text, form fields, buttons / links, error messages).

Built from the page's DOM, not from screenshots. Every control carries a `data-ag` id that actions refer to. Passwords are never shown
(the value is blanked), the user's email is shown as {{EMAIL}}, and everything is redacted for known secrets before it is sent.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from playwright.async_api import Page

from app.logging_setup import redact
from app.naukri.external_apply import EXTRACT_JS, NOISE_LABEL_RX

RESET_JS = "() => document.querySelectorAll('[data-ag]').forEach(e => e.removeAttribute('data-ag'))"  # stale ids must not collide with new ones

CLICKABLES_JS = r"""
(start) => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden';
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const out = [], seen = new Set(); let n = start;
  document.querySelectorAll("button, a[href], [role=button], [role=link], [role=tab], input[type=submit], input[type=button]").forEach(e => {
    if (e.disabled || e.getAttribute('aria-disabled') === 'true' || !vis(e)) return;
    const t = clean(e.innerText || e.value || e.getAttribute('aria-label') || e.title || '');
    if (!t || t.length > 80) return;
    const kind = (e.tagName === 'A' || e.getAttribute('role') === 'link') ? 'link' : 'button';
    const href = e.tagName === 'A' ? (e.getAttribute('href') || '').slice(0, 100) : '';
    const key = kind + '|' + t + '|' + href; if (seen.has(key)) return; seen.add(key);
    const id = String(++n); e.setAttribute('data-ag', id);
    out.push({id, kind, label: t, href});
  });
  return out.slice(0, 120);
}
"""

ERRORS_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const out = new Set();
  document.querySelectorAll("[role=alert], [aria-live=assertive], .error, .errors, .field-error, [class*=error i], [class*=invalid i]").forEach(e => {
    const t = (e.innerText || '').replace(/\s+/g, ' ').trim();
    if (vis(e) && t.length >= 3 && t.length <= 200) out.add(t);
  });
  return [...out].slice(0, 8);
}
"""

TEXT_JS = "() => (document.body && document.body.innerText || '').replace(/[ \\t]+/g, ' ').replace(/\\n{2,}/g, '\\n').trim()"


@dataclass
class Snapshot:
    url: str
    title: str
    text: str
    fields: list[dict] = field(default_factory=list)  # EXTRACT_JS dicts (radio / checkbox groups carry their own options)
    clickables: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    tabs: list[tuple[int, str, bool]] = field(default_factory=list)  # (index, url, is_current)
    digest: str = ""

    def ids(self) -> set[str]:
        out = {f["id"] for f in self.fields} | {c["id"] for c in self.clickables}
        for f in self.fields:
            out |= {o["id"] for o in f.get("options") or [] if isinstance(o, dict)}
        return out

    def field_by_id(self, aid: str) -> dict | None:
        for f in self.fields:
            if f["id"] == aid or any(isinstance(o, dict) and o["id"] == aid for o in f.get("options") or []):
                return f
        return None

    def clickable_by_id(self, aid: str) -> dict | None:
        return next((c for c in self.clickables if c["id"] == aid), None)


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: int(limit * 0.8)] + " ... " + text[-int(limit * 0.2):]


async def observe(page: Page, email: str = "", max_text: int = 2500, masks: tuple[tuple[str, str], ...] = ()) -> Snapshot:
    """Read the page. Never raises on a page that is busy navigating: that just yields a sparse snapshot.
    masks: (private text, placeholder) pairs (the candidate's email / phone when contact details are not shared with the LLM) replaced everywhere."""
    pages = [p for p in page.context.pages if not p.is_closed()]
    tabs = [(i, p.url, p is page) for i, p in enumerate(pages)]
    try:
        await page.evaluate(RESET_JS)
        fields = [f for f in await page.evaluate(EXTRACT_JS) if not NOISE_LABEL_RX.search((f.get("label") or f.get("name") or "").strip())]
        start = max([int(f["id"]) for f in fields] + [int(o["id"]) for f in fields for o in f.get("options") or [] if isinstance(o, dict)] + [0])
        clickables = await page.evaluate(CLICKABLES_JS, start)
        errors = await page.evaluate(ERRORS_JS)
        text = _short(await page.evaluate(TEXT_JS), max_text)
        title = await page.title()
    except Exception:  # noqa: BLE001 - mid-navigation: the next round will see the new page
        return Snapshot(page.url, "", "", tabs=tabs, digest="busy")
    def mask(t: str) -> str:
        for private, placeholder in masks:
            if private and len(private) >= 4:
                t = re.sub(re.escape(private), placeholder, t, flags=re.I)
        return t
    text, errors = mask(text), [mask(e) for e in errors]
    for f in fields:
        if f["type"] == "password":
            f["value"] = ""  # never shown
        elif email and (f.get("value") or "").lower() == email.lower():
            f["value"] = "{{EMAIL}}"
        else:
            f["value"] = mask(f.get("value") or "")
    sig = json.dumps([page.url, text[:600], [(f["label"], f["value"], f["invalid"], [o.get("checked") if isinstance(o, dict) else None for o in f["options"]]) for f in fields],
                      [c["label"] for c in clickables], errors])
    return Snapshot(page.url, title, text, fields, clickables, errors, tabs, hashlib.sha1(sig.encode()).hexdigest()[:12])


def render(s: Snapshot) -> str:
    """The text block put in the prompt (compact)."""
    lines = [f"URL: {s.url}", f"TITLE: {s.title[:120]}"]
    if len(s.tabs) > 1:
        lines.append("TABS: " + " | ".join(f"{i}{'*' if cur else ''}: {u[:70]}" for i, u, cur in s.tabs))
    lines += ["PAGE TEXT:", s.text or "(empty)"]
    if s.errors:
        lines += ["VALIDATION / ERROR MESSAGES ON THE PAGE:", *[f"- {e}" for e in s.errors]]
    lines.append("FORM FIELDS:" if s.fields else "FORM FIELDS: (none)")
    for f in s.fields:
        label = (f.get("label") or f.get("name") or "").strip()[:90]
        kind = "radio-group" if f["type"] == "radio" else ("checkbox-group" if f.get("group") else f["type"] if f["tag"] != "select" else "select")
        bits = [f"[{f['id']}] {kind} \"{label}\""]
        if f.get("required"):
            bits.append("REQUIRED")
        if f.get("invalid"):
            bits.append("INVALID")
        if f["type"] == "password":
            bits.append("(value hidden)")
        elif f["type"] in ("radio", "checkbox"):
            opts = ", ".join(f"{o['id']}:{o['label'][:40]}{'(chosen)' if o.get('checked') else ''}" for o in f["options"])
            bits.append(f"options=[{opts}]" if f.get("group") or f["type"] == "radio" else ("checked" if f["options"][0]["checked"] else "unchecked"))
        elif f["tag"] == "select":
            bits.append(f"value={f.get('value', '')!r} options={f['options'][:25]}")
        elif f["type"] != "file":
            bits.append(f"value={f.get('value', '')[:60]!r}")
        else:
            bits.append("(file upload)")
        lines.append(" ".join(bits))
    lines.append("BUTTONS / LINKS:" if s.clickables else "BUTTONS / LINKS: (none)")
    for c in s.clickables:
        lines.append(f"[{c['id']}] {c['kind']} \"{c['label']}\"" + (f" -> {c['href']}" if c.get("href") else ""))
    return redact("\n".join(lines))


def visible_has(text: str, evidence: str) -> bool:
    """Is the quoted evidence really on the page (whitespace / case-insensitive)?"""
    norm = lambda t: re.sub(r"\s+", " ", t).strip().lower()  # noqa: E731
    ev = norm(evidence)
    return len(ev) >= 6 and ev in norm(text)
