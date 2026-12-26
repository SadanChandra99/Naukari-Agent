"""'Apply on company site': follow the link to the employer's own application form and complete it from profile data.

Generic multi-step form filler (Greenhouse, Lever, Ashby, SmartRecruiters, Zoho Recruit, custom career pages ...). It keeps going
until it sees a success confirmation, or hits something only a human can do:
  * accounts: when a site needs one it signs in with the stored account for that site, or creates one with the user's email and a
    generated password (site_accounts.json, chmod 600) - `search.external_create_accounts`; "Continue with Google" is used if offered;
  * answers come from the profile (name, contact, address/city/state/pincode, passout year, CTC, notice, work authorisation, links ...),
    then the LLM, then sensible defaults - a field is never left blank;
  * validation errors are re-filled; the form is retried (`external_max_attempts`) and followed through up to `external_max_steps` pages;
  * it STOPS with status needs_review (job URL logged + notification) for: CAPTCHA, email verification / OTP, a required date of
    birth that is not in the profile, or a form that still fails validation. It never claims "applied" without a confirmation.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urljoin, urlparse

from playwright.async_api import Page

from app.ai.qa_agent import QAAgent, Question
from app.config import BrowserCfg, ProfileData
from app.db import models as m
from app.jobs import JobPosting
from app.naukri.site_accounts import SiteAccounts
from app.notify import Notifier
from app.util import resume_payload

log = logging.getLogger(__name__)

SUCCESS_RX = re.compile(r"thank(s| you) for (applying|your (application|interest|submission))|application (has been |was |is )?(submitted|received|sent|complete)|"
                        r"successfully (applied|submitted)|we('| ha)ve received your application|you('| ha)ve (successfully )?applied|"
                        r"your application (has been|was) (submitted|sent|received)|application (successful|confirmation)", re.I)
SUCCESS_URL_RX = re.compile(r"thank|confirmation|submitted|success|application-complete|applied", re.I)
ALREADY_EXISTS_RX = re.compile(r"already (registered|exists?|in use|been (taken|registered|used))|account (with this (e-?mail|address) )?(already )?exists|"
                               r"(e-?mail|user(name)?) (is )?(already|taken)|duplicate (user|account|e-?mail)", re.I)
APPLY_ENTRY_RX = re.compile(r"^(quick |easy |apply |i'?m interested|i am interested|start (your |the )?application|begin (your )?application)?"
                           r"(apply( now| today| online| here| to (this |the )?(position|job|role|opening|vacancy)| for (this |the )?(position|job|role|opening|vacancy|now))?|"
                           r"i'?m interested|i am interested|start (your |the )?application|begin (your )?application)\s*[>›»→]*$", re.I)
APPLY_ELSEWHERE_RX = re.compile(r"(apply|sign|log|continue)\s*(in\s*)?(with|using|via|through)\s+|linkedin|indeed|google|facebook|apple|microsoft|github|"
                                r"view jobs|similar|save|alert|refer", re.I)
VERIFY_RX = re.compile(r"verify your (email|e-mail)|verification (link|code|email|e-mail)|check your (inbox|email|e-mail)|confirm your (email|e-mail)|"
                       r"activate your account|we('| ha)ve sent (you )?(an? )?(email|code|link)|enter the (otp|code)", re.I)
SUBMIT_RX = re.compile(r"^\s*(submit( application)?|apply( now| for this job)?|send application|finish|complete application|"
                       r"next|continue|save and continue|review( application)?|create( an)? account|sign ?up|register( now)?|join( now)?|"
                       r"sign ?in|log ?in|login|proceed|done)\s*$", re.I)
FINAL_RX = re.compile(r"^\s*(submit|send application|finish|complete|apply)", re.I)
EMAIL_LABEL_RX = re.compile(r"^(e-?mail( address)?|user ?name|login( id)?|user id|email or username)\b", re.I)
# Controls that exist on every page of a site and are NOT part of an application form (language / region pickers, search, cookie banners).
NOISE_LABEL_RX = re.compile(r"display language|^language$|^country( / region)?$|^region$|^locale$|search( jobs)?$|^cookie|^select (a )?language", re.I)
BLOCKED_RX = re.compile(r"access denied|you don'?t have permission to access|request blocked|forbidden|unusual traffic|automated (access|requests)|"
                        r"are you (a )?human|verify you are (a )?human|pardon our interruption|attention required|bot (detected|protection)", re.I)
CONSENT_RX = re.compile(r"agree|consent|terms|privacy|acknowledge|certify|confirm that|i have read|gdpr|data processing", re.I)

# JS: collect every visible form control with a best-effort human label. Elements get data-ag ids to re-find them.
EXTRACT_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden';
  const clean = s => (s || '').replace(/\s+/g, ' ').replace(/\*/g, '').trim();
  const labelOf = e => {
    if (e.labels && e.labels.length) return clean(e.labels[0].innerText);
    const al = e.getAttribute('aria-label'); if (al) return clean(al);
    const lb = e.getAttribute('aria-labelledby');
    if (lb) { const t = lb.split(' ').map(i => document.getElementById(i)?.innerText || '').join(' '); if (clean(t)) return clean(t); }
    const wrap = e.closest('label'); if (wrap) return clean(wrap.innerText);
    let p = e.parentElement;
    for (let i = 0; i < 4 && p; i++, p = p.parentElement) {
      const l = p.querySelector('label, legend, [class*=label], [class*=question]');
      if (l && l.innerText && !l.contains(e) ) return clean(l.innerText);
    }
    return clean(e.placeholder || e.name || e.id);
  };
  const groupLabel = e => {
    const fs = e.closest('fieldset'); const lg = fs && fs.querySelector('legend'); if (lg) return clean(lg.innerText);
    const al = clean(e.getAttribute('aria-label') || ''); if (e.type === 'radio' && al.length > 8 && /[?:*]|\s/.test(al)) return al;  // custom radios carry the question as aria-label
    let p = e.parentElement;
    for (let i = 0; i < 5 && p; i++, p = p.parentElement) {
      const l = p.querySelector('legend, [class*=question], [class*=label], label:not([for])');
      if (l && !l.contains(e) && clean(l.innerText).length > 2) return clean(l.innerText);
    }
    return clean(e.name);
  };
  const out = [], seenGroups = {}; let n = 0;
  document.querySelectorAll('input, textarea, select').forEach(e => {
    const type = (e.type || e.tagName).toLowerCase();
    if (['hidden','submit','button','image','reset'].includes(type) || e.disabled) return;
    if (type !== 'file' && !vis(e)) return;
    const id = String(++n); e.setAttribute('data-ag', id);
    const base = {id, tag: e.tagName.toLowerCase(), type, required: e.required || e.getAttribute('aria-required') === 'true',
                  value: e.value || '', name: e.name || '', placeholder: e.placeholder || '',
                  combo: e.getAttribute('role') === 'combobox' || e.getAttribute('aria-autocomplete') === 'list' || e.getAttribute('aria-haspopup') === 'listbox',
                  invalid: e.getAttribute('aria-invalid') === 'true' || (!!e.validity && !e.validity.valid && type !== 'file')};
    if (type === 'radio' || type === 'checkbox') {
      const key = type + ':' + (e.name || groupLabel(e));
      const lbl = labelOf(e), grp = groupLabel(e);
      const optionText = () => {  // custom radios: the answer text ("Yes") sits in a sibling of the input, not in a <label>
        const same = t => t === lbl || t === grp || t.includes(lbl) && lbl.length > 3;
        const lab = e.id && document.querySelector('label[for="' + CSS.escape(e.id) + '"]');
        const own = lab && clean(lab.innerText);
        if (own && !same(own)) return own;
        let p = e.parentElement;
        for (let i = 0; i < 3 && p; i++, p = p.parentElement) {
          const t = clean(p.innerText);
          if (t && t.length <= 80 && !same(t)) return t;
        }
        return '';
      };
      const opt = {id, label: (lbl && lbl !== grp && !grp.includes(lbl)) ? lbl : (optionText() || lbl), checked: e.checked};
      if (type === 'radio' || (e.name && document.querySelectorAll('input[type=checkbox][name="'+CSS.escape(e.name)+'"]').length > 1)) {
        if (seenGroups[key]) { seenGroups[key].options.push(opt); return; }
        const g = {...base, label: groupLabel(e), options: [opt], group: true}; seenGroups[key] = g; out.push(g); return;
      }
      out.push({...base, label: labelOf(e), options: [opt], group: false}); return;
    }
    const f = {...base, label: labelOf(e), options: []};
    if (e.tagName === 'SELECT') f.options = [...e.options].map(o => clean(o.text)).filter(t => t && !/^(select|choose|please)/i.test(t));
    out.push(f);
  });
  return out;
}
"""


@dataclass
class ExternalResult:
    status: str
    reason: str
    url: str = ""
    retryable: bool = False  # a fresh attempt might succeed (flaky widget / unexpected page), unlike CAPTCHA or missing data


@dataclass
class ExternalOpts:
    create_accounts: bool = True
    max_attempts: int = 2
    max_steps: int = 15
    accounts: SiteAccounts | None = None
    folder: Path | None = None  # the user's own folder (cover_letter.* lives here)
    playbook: dict | None = None  # what the user taught for company sites: {host: {"entry_clicks": [...]}}


class ExternalApplier:
    def __init__(self, bc: BrowserCfg, qa: QAAgent, notifier: Notifier, headless: bool, challenge_wait: int = 300) -> None:
        self.bc, self.qa, self.notifier, self.headless, self.challenge_wait = bc, qa, notifier, headless, challenge_wait
        self.opts = ExternalOpts()
        self._pw = ""  # password to type into password fields during an account step
        self._account_email = ""
        self._resume_for_chooser = ""
        self._fresh_accounts: set[str] = set()

    def configure(self, create_accounts: bool, max_attempts: int, max_steps: int, folder: str | Path | None) -> None:
        """Per-run options (the applier instance is per run, so this never leaks between users)."""
        from app.teach.recorder import load_playbook
        self.opts = ExternalOpts(create_accounts, max_attempts, max_steps, SiteAccounts(folder) if folder else None, Path(folder) if folder else None,
                                 load_playbook(folder) if folder else {})

    # ---- entry: called on the Naukri job page ---------------------------------------------- #
    async def apply_from_naukri(self, page: Page, job: JobPosting, data: ProfileData, profile: str,
                                resume_path: str, button_selector: str) -> ExternalResult:
        ctx = page.context
        res = ExternalResult(m.NEEDS_REVIEW, "company site not attempted")
        for attempt in range(1, self.opts.max_attempts + 1):
            before = set(ctx.pages)
            try:
                async with ctx.expect_page(timeout=9000) as pi:
                    await page.locator(button_selector).first.click()
                ext = await pi.value
            except Exception:  # noqa: BLE001 - same-tab navigation (no popup)
                await page.wait_for_timeout(2500)
                new = [p for p in ctx.pages if p not in before]
                ext = new[0] if new else page
            try:
                await ext.wait_for_load_state("domcontentloaded", timeout=30000)
                await ext.wait_for_timeout(2500)
                res = await self.fill_and_submit(ext, job, data, profile, resume_path)
            except Exception as e:  # noqa: BLE001 - a crashed attempt is retried, not fatal
                log.warning("company-site attempt %d crashed: %s", attempt, type(e).__name__)
                res = ExternalResult(m.NEEDS_REVIEW, f"company site error: {type(e).__name__}", getattr(ext, "url", ""), True)
            finally:
                if ext is not page and not ext.is_closed():
                    await ext.close()
            if res.status == m.APPLIED or not res.retryable:
                return res
            log.info("company-site attempt %d/%d did not finish (%s); retrying", attempt, self.opts.max_attempts, res.reason[:80])
            if ext is page:  # same-tab flow: go back to the job page for the next attempt
                await page.go_back()
        return res

    # ---- generic form flow (also used directly in tests) ------------------------------------- #
    async def fill_and_submit(self, page: Page, job: JobPosting, data: ProfileData, profile: str,
                              resume_path: str) -> ExternalResult:
        o = self.opts
        start_url = page.url
        tried_google = tried_signup_link = False
        auth_tries, stuck, last_sig = 0, 0, ""
        self._active, self._pw, self._account_email = page, "", data.email
        self._resume_for_chooser = resume_path
        for step in range(1, o.max_steps + 1):
            page = self._active
            url = page.url
            if await self._success(page, start_url):
                return ExternalResult(m.APPLIED, f"company site: submitted ({step - 1} step(s))", url)
            fields = await page.evaluate(EXTRACT_JS)
            sig = json.dumps([url, [(f.get("label"), f.get("value"), f.get("invalid")) for f in fields]])
            stuck = stuck + 1 if sig == last_sig else 0
            last_sig = sig
            if stuck >= 1:
                bad = [f.get("label") or f.get("name") for f in fields if f.get("invalid")]
                return await self._needs_review(job, url, "the form keeps rejecting the submission" + (f" (check: {'; '.join(bad[:5])})" if bad else ""), True)
            has_pw = bool(await page.locator("input[type='password']:visible").count())

            # Login wall: Google SSO first, then a stored/new site account
            if not tried_google and (not fields or has_pw):
                btn = await self._google_button(page)
                if btn is not None:
                    tried_google = True
                    err = await self._google_sso(page, btn, data)
                    if err:
                        return await self._needs_review(job, page.url, err)
                    continue
            if (stop := await self._captcha(page)):
                return await self._needs_review(job, url, stop)
            if not fields and (reason := await self._verification_wall(page, data)):
                if await self._verify_by_gmail(page, url):  # opened Gmail in a new tab, clicked the verify link: carry on from there
                    continue
                return await self._needs_review(job, url, reason)
            if has_pw:
                auth_tries += 1
                verdict = await self._account_step(page, url, tried_signup_link, auth_tries)
                if verdict == "link":
                    tried_signup_link = True
                    await page.wait_for_timeout(2500)
                    continue
                if verdict:
                    return await self._needs_review(job, url, verdict)
            if (why := await self._blocked(page)):  # the site refuses automated visitors: say so instead of "no form found"
                return await self._needs_review(job, url, why)
            real = [f for f in fields if not NOISE_LABEL_RX.search((f.get("label") or f.get("name") or "").strip())]
            if len(real) < 2 and not any(f.get("required") for f in real):  # a landing page: the job text and an Apply button (maybe a language picker)
                before = set(page.context.pages)
                if await self._replay_taught_entry(page) or await self._click_apply_entry(page):
                    await page.wait_for_timeout(1500)
                    page = await self._follow_new_tab(page, before)
                    await page.wait_for_timeout(2500)
                    continue
                if not fields:
                    return await self._needs_review(job, url, "no application form found on the company page", True)

            missing = await self._fill_fields(page, fields, job, data, profile, resume_path)
            if missing:
                return await self._needs_review(job, url, "could not answer required field(s): " + "; ".join(missing[:5]))
            if await self._success(page, start_url):  # filling a field can itself complete the application
                return ExternalResult(m.APPLIED, f"company site: submitted ({step} step(s))", page.url)
            before = set(page.context.pages)
            if not await self._click_submit(page):
                return await self._needs_review(job, url, "no submit/next button found", True)
            await page.wait_for_timeout(1500)
            await self._follow_new_tab(page, before)
            await self._active.wait_for_timeout(2500)

        return await self._needs_review(job, page.url, "form needed more than %d steps" % o.max_steps, True)

    # ---- pieces ---------------------------------------------------------------------------- #
    async def _success(self, page: Page, start_url: str = "") -> bool:
        try:
            if SUCCESS_RX.search((await page.inner_text("body", timeout=3000))[:6000]):
                return True
            path = urlparse(page.url).path
            return page.url != start_url and bool(SUCCESS_URL_RX.search(path)) and not await page.locator("input:visible, textarea:visible, select:visible").count()
        except Exception:  # noqa: BLE001
            return False

    async def _captcha(self, page: Page) -> str:
        """CAPTCHA is never bypassed: headed mode waits for the human, headless gives up."""
        sel = "iframe[src*='recaptcha'], iframe[src*='hcaptcha'], .g-recaptcha, .h-captcha"
        if await page.locator(f"{sel}, [class*='captcha' i]:visible").count():
            if self.headless:
                return "CAPTCHA on the company site (needs a human)"
            log.warning("CAPTCHA on company site; waiting up to %ss for you to solve it", self.challenge_wait)
            try:
                await page.wait_for_selector(sel, state="detached", timeout=self.challenge_wait * 1000)
            except Exception:  # noqa: BLE001
                return "CAPTCHA not solved in time"
        return ""

    async def _verification_wall(self, page: Page, data: ProfileData) -> str:
        """After sign-up many sites say 'check your email'. Only the user can open that mail."""
        try:
            text = (await page.inner_text("body", timeout=3000))[:4000]
        except Exception:  # noqa: BLE001
            return ""
        if VERIFY_RX.search(text):
            return f"the site wants the email {data.email} verified (check that inbox / enter the code), then run again - the site account is saved"
        return ""

    async def _verify_by_gmail(self, page: Page, url: str) -> bool:
        """'Verify your email': open the user's Gmail in a new tab, open the company's mail, follow the verify link (in a new tab of THIS
        browser so the verified session continues the application)."""
        from app.teach.mailbox import find_verification_link, is_connected
        folder = self.opts.folder
        if folder is None or not is_connected(folder):
            return False
        try:
            link = await find_verification_link(page.context.browser, folder)
        except Exception as e:  # noqa: BLE001
            log.warning("gmail verification failed: %s", type(e).__name__)
            return False
        if not link:
            return False
        tab = await page.context.new_page()
        try:
            await tab.goto(link, wait_until="domcontentloaded", timeout=45000)
        except Exception:  # noqa: BLE001
            await tab.close()
            return False
        await tab.wait_for_timeout(3000)
        self._active = tab
        log.info("email verified through Gmail", extra={"ctx": {"site": url[:80]}})
        return True

    async def _account_step(self, page: Page, url: str, tried_signup_link: bool, auth_tries: int) -> str:
        """The page has a password field. Returns '' to let the normal filler handle it (sign-in or sign-up form),
        'link' after clicking a 'create account' link, or the reason to stop."""
        o = self.opts
        if not o.create_accounts or o.accounts is None:
            return "company site requires an account / login (account creation is off for this user)"
        if auth_tries > 4:
            return "could not sign in / create an account on the company site (it kept asking again)"
        signup = await page.locator("input[type='password']:visible").count() >= 2 or bool(
            await page.locator("input[type='password'][name*='confirm' i]:visible, input[type='password'][placeholder*='confirm' i]:visible").count())
        stored = o.accounts.get(url)
        if signup:
            fresh = stored is None
            acc = stored or o.accounts.create(url, self._account_email)
            if fresh:
                self._fresh_accounts.add(url)
            body = ""
            try:
                body = (await page.inner_text("body", timeout=2000))[:3000]
            except Exception:  # noqa: BLE001
                pass
            if stored and ALREADY_EXISTS_RX.search(body):  # sign-up refused: the account exists -> NOW sign in
                if url in self._fresh_accounts:  # the password we just generated cannot be the real one
                    o.accounts.forget(url)
                    return ("an account for this email already exists on this site and I don't have its password: reset it via 'Forgot password' "
                            "(the reset mail goes to the same inbox), or save the real password in site_accounts.json, then run again")
                return "link" if await self._click_text(page, r"sign ?in|log ?in") == "" else "account exists on the site but sign-in is unavailable"
            self._pw = acc["password"]
            return ""
        if stored:
            self._pw = stored["password"]
            return ""
        if not tried_signup_link and await self._click_text(page, r"create( an)? account|sign ?up|register|new (user|candidate)|join") == "":
            return "link"
        acc = o.accounts.create(url, self._account_email)  # single password box and no sign-up link: assume sign-up by password only
        self._pw = acc["password"]
        return ""

    async def _click_text(self, page: Page, pattern: str) -> str:
        """Click a link/button by its text. Returns '' on success (so callers can `or reason`), else 'not found'."""
        rx = re.compile(pattern, re.I)
        for role in ("link", "button"):
            loc = page.get_by_role(role, name=rx)
            if await loc.count():
                try:
                    await loc.first.click(timeout=5000)
                    return ""
                except Exception:  # noqa: BLE001
                    continue
        return "not found"

    # ---- Google sign-in ("Continue with Google") ------------------------------------------- #
    GOOGLE_RX = re.compile(r"(sign|log)[\s-]*(in|up)\s+with\s+google|continue\s+with\s+google|use\s+(my\s+)?google|^\s*google\s*$", re.I)

    async def _google_button(self, page: Page):
        for role in ("button", "link"):
            loc = page.get_by_role(role, name=self.GOOGLE_RX)
            if await loc.count():
                return loc.first
        alt = page.locator("[aria-label*='Google' i]:visible, [data-provider='google']:visible, a[href*='accounts.google.com']:visible, "
                           "button:has-text('Google'):visible").first
        return alt if await alt.count() else None

    async def _google_sso(self, page: Page, btn, data: ProfileData) -> str:
        """Click 'Continue with Google' and pick the profile's Google account. Returns '' on success, else the reason.
        It NEVER types a Google password: the Google account must already be signed in in this browser (log in to Google
        once in the headed browser; the session is saved with the Naukri cookies). If Google asks for a password / 2-step
        verification, headed mode waits for you to finish it; headless gives up and flags the job for review."""
        email = (data.email or "").lower()
        ctx = page.context
        before = set(ctx.pages)
        try:
            async with ctx.expect_page(timeout=6000) as pi:
                await btn.click(timeout=8000)
            gp = await pi.value
        except Exception:  # noqa: BLE001 - same-tab redirect to Google
            await page.wait_for_timeout(2500)
            new = [p for p in ctx.pages if p not in before]
            gp = new[0] if new else page
        try:
            await gp.wait_for_load_state("domcontentloaded", timeout=20000)
            await gp.wait_for_timeout(2000)
            for _ in range(6):
                if "google.com" not in gp.url:
                    break
                # account chooser: click the tile for this profile's email
                tile = gp.locator(f"[data-identifier='{email}' i], [data-email='{email}' i]").first if email else None
                if tile is not None and await tile.count():
                    await tile.click(timeout=6000)
                    await gp.wait_for_timeout(2500)
                    continue
                # consent / continue screens
                cont = gp.get_by_role("button", name=re.compile(r"^\s*(continue|allow|next|confirm|yes)\s*$", re.I))
                if await cont.count() and not await gp.locator("input[type='password']:visible, input[type='email']:visible").count():
                    await cont.first.click(timeout=6000)
                    await gp.wait_for_timeout(2500)
                    continue
                # needs a password / 2FA / new login: only a human can do that
                if await gp.locator("input[type='password']:visible, input[type='email']:visible, #totpPname, #challenge").count():
                    if self.headless:
                        return "Google needs you to sign in first (log in to Google once in the headed browser)"
                    log.warning("Google sign-in needs you (password / 2-step); waiting up to %ss", self.challenge_wait)
                    try:
                        await gp.wait_for_url(lambda u: "google.com" not in u, timeout=self.challenge_wait * 1000)
                    except Exception:  # noqa: BLE001
                        return "Google sign-in was not completed in time"
                    break
                await gp.wait_for_timeout(2000)
            else:
                return "could not get through the Google account chooser"
        except Exception as e:  # noqa: BLE001
            return f"Google sign-in failed: {type(e).__name__}"
        # popup flow: the popup closes and the original page continues; redirect flow: gp is the page itself
        if gp is not page and not gp.is_closed():
            try:
                await gp.wait_for_event("close", timeout=15000)
            except Exception:  # noqa: BLE001
                pass
        self._active = gp if (gp is page) else page
        await self._active.wait_for_timeout(3500)
        return ""

    async def _follow_new_tab(self, page: Page, before: set) -> Page:
        """An Apply / Next button may open the form in a NEW TAB: carry on in that tab."""
        new = [p for p in page.context.pages if p not in before and not p.is_closed()]
        if not new:
            return page
        try:
            await new[-1].wait_for_load_state("domcontentloaded", timeout=20000)
        except Exception:  # noqa: BLE001
            pass
        self._active = new[-1]
        return new[-1]

    async def _blocked(self, page: Page) -> str:
        try:
            title = (await page.title()) or ""
            text = (await page.inner_text("body", timeout=3000))[:600]
        except Exception:  # noqa: BLE001
            return ""
        if BLOCKED_RX.search(title) or (len(text) < 500 and BLOCKED_RX.search(text)):
            return f"the company site refused the automated visit ({title[:40] or text[:40].strip()!r}): apply on it by hand"
        return ""

    def _taught_answer(self, url: str, label: str) -> str | None:
        from app.teach.recorder import host_of, norm_label
        site = (self.opts.playbook or {}).get(host_of(url)) or {}
        return (site.get("answers") or {}).get(norm_label(label))

    async def _click_choosing_resume(self, page: Page, loc) -> bool:
        """Click a button. If it opens the computer's file picker ('Autofill with resume', 'Upload'), choose the user's resume in it directly
        (no Finder window): Playwright intercepts the chooser and attaches the file."""
        resume = self._resume_for_chooser
        if resume and Path(resume).exists():
            try:
                async with page.expect_file_chooser(timeout=3500) as fc:
                    await loc.first.click(timeout=5000)
                chooser = await fc.value
                await chooser.set_files(str(resume))
                await page.wait_for_timeout(2500)
                return True
            except Exception:  # noqa: BLE001 - no chooser opened: it was an ordinary click (already performed unless the click itself failed)
                return False
        await loc.first.click(timeout=5000)
        return True

    async def _replay_taught_entry(self, page: Page) -> bool:
        """The user showed (Teach mode) which buttons open the form on this company site: press them in order."""
        from app.teach.recorder import host_of
        steps = ((self.opts.playbook or {}).get(host_of(page.url)) or {}).get("entry_clicks") or []
        clicked = False
        for text in steps:
            for loc in (page.get_by_role("button", name=re.compile("^\\s*" + re.escape(text) + "\\s*$", re.I)),
                        page.get_by_role("link", name=re.compile("^\\s*" + re.escape(text) + "\\s*$", re.I))):
                if await loc.count():
                    try:
                        if re.search(r"auto.?fill|resume|cv|upload|attach|select (a )?file", text, re.I):
                            await self._click_choosing_resume(page, loc)
                        else:
                            await loc.first.click(timeout=5000)
                        clicked = True
                        await page.wait_for_timeout(1500)
                        break
                    except Exception:  # noqa: BLE001
                        continue
        return clicked

    async def _click_apply_entry(self, page: Page) -> bool:
        """A job-description page: find its own Apply control by what it SAYS ("Apply Now", "Apply to position", "I'm interested"...), not by its
        accessible name (sites append the job title: aria-label "Apply Now Software Engineer"). Links are followed directly (no new-tab guessing);
        "Apply with LinkedIn/Google/Indeed" and similar are never used."""
        cands = page.locator("a:visible, button:visible, [role='button']:visible, input[type='submit']:visible")
        for i in range(min(await cands.count(), 120)):
            el = cands.nth(i)
            try:
                txt = " ".join(((await el.inner_text(timeout=1500)) or (await el.get_attribute("value")) or "").split())
            except Exception:  # noqa: BLE001
                continue
            if not txt or len(txt) > 40 or not APPLY_ENTRY_RX.match(txt) or APPLY_ELSEWHERE_RX.search(txt):
                continue
            href = (await el.get_attribute("href")) or ""
            try:
                if href and not href.startswith(("#", "javascript:", "mailto:")):
                    await page.goto(urljoin(page.url, href), wait_until="domcontentloaded", timeout=45000)
                else:
                    await el.click(timeout=5000)
                return True
            except Exception:  # noqa: BLE001
                continue
        return False

    async def _click_submit(self, page: Page) -> bool:
        cands = page.locator("button:visible, input[type='submit']:visible, a[role='button']:visible")
        n = await cands.count()
        best = None
        for i in range(min(n, 40)):
            el = cands.nth(i)
            txt = (await el.inner_text()).strip() if await el.evaluate("e => e.tagName") != "INPUT" else (await el.get_attribute("value") or "")
            if SUBMIT_RX.match(txt):
                final = FINAL_RX.match(txt)
                if final:  # a final-submit button always wins over 'next'
                    best = el
                    break
                best = best or el
        if best is None:
            return False
        await best.scroll_into_view_if_needed()
        await best.click(timeout=8000)
        return True

    async def _fill_fields(self, page: Page, fields: list[dict], job: JobPosting, data: ProfileData, profile: str,
                           resume_path: str) -> list[str]:
        """Fill every field we can (profile -> LLM -> defaults); return labels of REQUIRED fields we could not fill."""
        missing: list[str] = []
        for f in fields:
            loc = page.locator(f'[data-ag="{f["id"]}"]').first
            label, typ = (f.get("label") or f.get("name") or "").strip(), f["type"]
            try:
                if typ == "file":
                    if re.search(r"cover", label, re.I):
                        if not f["required"]:
                            continue
                        letter = next(iter(sorted(self.opts.folder.glob("cover_letter.*"))), None) if self.opts.folder else None
                        if letter is not None and self.qa.is_linkedin(job):  # the user's OWN letter, never the resume or a made-up one
                            await loc.set_input_files(str(letter))
                        elif self.qa.is_linkedin(job):
                            missing.append(f"{label} (a cover letter file is required: save yours as cover_letter.pdf in the user's folder)")
                        elif resume_path and Path(resume_path).exists():
                            await loc.set_input_files(resume_payload(resume_path, data.name))
                        continue
                    if resume_path and Path(resume_path).exists():
                        await loc.set_input_files(resume_payload(resume_path, data.name))
                    elif f["required"]:
                        missing.append(f"{label} (no resume file)")
                    continue
                if typ == "password":
                    if self._pw:
                        await loc.fill(self._pw)
                    continue
                if typ == "checkbox" and not f.get("group"):
                    if CONSENT_RX.search(label) and not f["options"][0]["checked"]:
                        await loc.check()
                    elif f["required"] and not f["options"][0]["checked"]:
                        await loc.check()  # a required box we can't judge (e.g. 'I am not a robot' is handled elsewhere): tick it
                    continue
                if typ in ("text", "email", "tel", "url", "number", "textarea", "search", "date") and f.get("value", "").strip() and not f.get("invalid"):
                    continue  # prefilled (by the site or by an earlier step)
                if EMAIL_LABEL_RX.match(label) and typ in ("text", "email") and self._account_email:
                    await loc.fill(self._account_email)
                    continue
                if typ == "date":
                    await loc.fill(self._date_value(label, data))
                    continue

                itype = {"radio": "radio", "checkbox": "checkbox", "select": "dropdown", "textarea": "textarea",
                         "number": "number"}.get(typ, "text")
                if f["tag"] == "select":
                    itype = "dropdown"
                opts = [o["label"] for o in f["options"]] if f["tag"] != "select" else f["options"]
                if not label:
                    continue
                if (taught := self._taught_answer(page.url, label)) is not None:  # what the user showed for THIS site wins
                    await self._apply_answer(page, loc, f, itype, taught)
                    continue
                ans = await self.qa.answer(profile, data, Question(label, itype, opts), job)
                if ans.action != "answer" or not ans.value:
                    if f["required"] or f.get("invalid"):
                        missing.append(label + (" (not in your profile: add it and run again)" if ans.source == "unset" else ""))
                    continue
                await self._apply_answer(page, loc, f, itype, ans.value)
            except Exception as e:  # noqa: BLE001 - one odd widget must not abort the form
                log.warning("external field '%s' failed: %s %s", label[:60], type(e).__name__, str(e).split("Call log")[0].strip()[:120])
                if f["required"]:
                    missing.append(label)
        return missing

    @staticmethod
    def _date_value(label: str, data: ProfileData) -> str:
        """ISO date for <input type=date>: date of birth from the profile, else the earliest start date (today + notice)."""
        if re.search(r"birth|dob", label, re.I) and data.date_of_birth:
            return data.date_of_birth
        return (date.today() + timedelta(days=int(data.notice_period_days or 0))).isoformat()

    @staticmethod
    def _reformat_date(value: str, placeholder: str) -> str:
        """Answer dates come as YYYY-MM-DD; match the field's placeholder style (dd/mm/yyyy, mm/dd/yyyy, dd-mm-yyyy)."""
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return value
        d = datetime.strptime(value, "%Y-%m-%d")
        ph = placeholder.lower()
        for token, fmt in (("dd/mm/yyyy", "%d/%m/%Y"), ("dd-mm-yyyy", "%d-%m-%Y"), ("mm/dd/yyyy", "%m/%d/%Y"), ("dd.mm.yyyy", "%d.%m.%Y"), ("mm-dd-yyyy", "%m-%d-%Y")):
            if token in ph:
                return d.strftime(fmt)
        return value

    async def _apply_answer(self, page: Page, loc, f: dict, itype: str, value: str) -> None:
        if f["tag"] == "select":
            try:
                await loc.select_option(label=value)
            except Exception:  # noqa: BLE001 - option text differs slightly: pick the closest option
                best = next((o for o in f["options"] if value.lower() in o.lower() or o.lower() in value.lower()), None)
                if best is None:
                    raise
                await loc.select_option(label=best)
        elif itype in ("radio", "checkbox"):
            wanted = value.split("||")
            for o in f["options"]:
                if o["label"] in wanted:
                    await self._check_option(page, o["id"])
        elif f.get("combo"):  # react-select style typeahead: type, then choose the first suggestion
            await loc.click()
            await loc.fill(value)
            await page.wait_for_timeout(600)
            opt = page.locator("[role='option']:visible").first
            if await opt.count():
                await opt.click(timeout=4000)
            else:
                await loc.press("Tab")  # keep the typed text; Enter could submit the whole form early
        else:
            await loc.fill(self._reformat_date(value, f.get("placeholder", "")))

    @staticmethod
    async def _check_option(page: Page, oid: str) -> None:
        """Tick a radio / checkbox. Custom-styled ones (LinkedIn Easy Apply, Workday...) hide the real <input> at zero size, so a plain check()
        errors out: fall back to its <label>, then the clickable wrapper around it, then a script click, and confirm it really is ticked."""
        loc = page.locator(f'[data-ag="{oid}"]').first
        iid = await loc.get_attribute("id")
        attempts = [lambda: loc.check(force=True, timeout=2500)]
        if iid:
            attempts.append(lambda: page.locator(f'label[for="{iid}"]').first.click(timeout=2500))
        attempts += [lambda: loc.locator("xpath=ancestor::div[2]").first.click(timeout=2500), lambda: loc.evaluate("e => e.click()")]
        for attempt in attempts:
            try:
                await attempt()
                await page.wait_for_timeout(150)
                if await loc.is_checked():
                    return
            except Exception:  # noqa: BLE001
                continue
        raise RuntimeError("could not tick the option")

    async def _needs_review(self, job: JobPosting, url: str, why: str, retryable: bool = False) -> ExternalResult:
        log.warning("company-site application needs you: %s", why, extra={"ctx": {"job": job.title, "url": url}})
        await self.notifier.notify("qa_pause", f"Finish manually: {job.title} @ {job.company}", f"{why}\n{url}")
        return ExternalResult(m.NEEDS_REVIEW, f"{why} | {url}", url, retryable)
