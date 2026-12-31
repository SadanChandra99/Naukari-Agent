"""The agent's action vocabulary: parse + validate what the LLM sent, then execute it with Playwright.

Nothing outside the vocabulary runs, an id that is not in the current snapshot is refused, and no LLM text is ever evaluated as code.
The VALUE of a field never comes from the LLM: it is looked up from the profile by the existing form filler (taught answers -> rules ->
cache -> LLM-with-profile-only -> policy), so the agent can steer but can not make facts up.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin

from playwright.async_api import Page

from app.agent_apply import guards
from app.agent_apply.observer import Snapshot
from app.ai.qa_agent import Question
from app.config import AgentApplyCfg, ProfileData
from app.jobs import JobPosting
from app.naukri.external_apply import CONSENT_RX, ExternalApplier, ExternalResult
from app.naukri.site_accounts import site_key

VOCAB = ("click", "fill", "select", "check", "upload_resume", "press", "goto", "wait", "switch_tab", "request_user_input", "read_email_otp",
         "open_email_verification_link", "finish")
FINISH_STATUSES = ("applied", "needs_review", "skipped", "failed")
PLACEHOLDER_RX = re.compile(r"\{\{\s*(EMAIL|PASSWORD|NEW_PASSWORD|OTP|ANSWER)\s*\}\}")

# Visible required controls that are still empty / invalid. Read-only: it never touches the ids the model is using.
GATE_JS = r"""
() => {
  const vis = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length) && getComputedStyle(e).visibility !== 'hidden';
  const clean = s => (s || '').replace(/\s+/g, ' ').replace(/\*/g, '').trim();
  const out = [], seen = new Set();
  document.querySelectorAll('input, textarea, select').forEach(e => {
    const t = (e.type || e.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'image', 'reset'].includes(t) || e.disabled) return;
    if (t !== 'file' && !vis(e)) return;
    const req = e.required || e.getAttribute('aria-required') === 'true';
    let empty = false;
    if (t === 'checkbox') empty = req && !e.checked;
    else if (t === 'radio') { const g = e.name ? [...document.getElementsByName(e.name)] : [e]; empty = req && !g.some(x => x.checked); }
    else if (t === 'file') empty = req && !(e.files && e.files.length);
    else empty = req && !(e.value || '').trim();
    const bad = !empty && (e.getAttribute('aria-invalid') === 'true' || (!!e.validity && !e.validity.valid && t !== 'file'));
    if (!empty && !bad) return;
    const lbl = clean((e.labels && e.labels[0] && e.labels[0].innerText) || e.getAttribute('aria-label') || e.placeholder || e.name || e.id);
    const key = (e.name || lbl) + t; if (seen.has(key)) return; seen.add(key);
    out.push((lbl || t) + (empty ? '' : ' (invalid)'));
  });
  return out;
}
"""


class ActionError(Exception):
    """The action was refused or failed; the message goes back to the LLM as feedback."""


class Terminate(Exception):
    """The job ends here (needs a human, or a hard stop)."""

    def __init__(self, result: ExternalResult) -> None:
        super().__init__(result.reason)
        self.result = result


@dataclass
class Action:
    name: str
    args: dict = field(default_factory=dict)

    def describe(self, snap: Snapshot | None = None) -> str:
        label = ""
        if snap is not None and (i := self.args.get("id")):
            f = snap.field_by_id(str(i))
            c = snap.clickable_by_id(str(i))
            label = (f.get("label") if f else c["label"] if c else "") or ""
        return f"{self.name}" + (f" [{self.args['id']}] '{label[:40]}'" if self.args.get("id") else "") + (
            f" {self.args['url'][:60]}" if self.args.get("url") else "") + (f" {self.args['key']}" if self.args.get("key") else "")


@dataclass
class Outcome:
    text: str
    changed: bool = False  # the page probably changed: later actions of this reply are dropped and the page is read again


def parse_actions(obj: dict, snap: Snapshot, max_n: int) -> list[Action]:
    """Validate the LLM reply. Raises ActionError (with a message the model can learn from) for anything outside the vocabulary."""
    raw = obj.get("actions")
    if raw is None and obj.get("action"):
        raw = [{"action": obj.get("action"), "args": obj.get("args") or {}}]
    if not isinstance(raw, list) or not raw:
        raise ActionError('the reply has no action: send {"thought_summary": ..., "actions": [{"action": ..., "args": {...}}]}')
    if len(raw) > max_n:  # never cut a reply short silently: the final Submit click would be the part that is dropped
        raise ActionError(f"too many actions in one reply ({len(raw)}); send at most {max_n} and continue on the next turn")
    ids, out = snap.ids(), []
    for item in raw:
        if not isinstance(item, dict):
            raise ActionError("each action must be an object {\"action\": name, \"args\": {...}}")
        name, args = str(item.get("action", "")).strip(), item.get("args") or {}
        if name not in VOCAB:
            raise ActionError(f"unknown action '{name[:30]}'. The only actions are: {', '.join(VOCAB)}")
        if not isinstance(args, dict):
            raise ActionError(f"'{name}': args must be an object")
        if name in ("click", "fill", "select", "check", "upload_resume"):
            aid = str(args.get("id", "")).strip()
            if aid not in ids:
                raise ActionError(f"'{name}': there is no element with id '{aid[:20]}' on the current page (ids come from the latest snapshot)")
            args["id"] = aid
        if name == "read_email_otp" and args.get("id") not in (None, ""):
            aid = str(args["id"]).strip()
            if aid not in ids:
                raise ActionError(f"'read_email_otp': there is no element with id '{aid[:20]}' on the current page")
            args["id"] = aid
        if name in ("fill", "select"):
            args["value"] = str(args.get("value", "{{ANSWER}}"))[:500]
        if name == "check":
            args["checked"] = bool(args.get("checked", True))
        if name == "press" and args.get("key") not in guards.KEYS:
            raise ActionError(f"'press': key must be one of {sorted(guards.KEYS)}")
        if name == "goto":
            url = str(args.get("url", "")).strip()
            if not re.match(r"https?://", url) or len(url) > 500:
                raise ActionError("'goto': url must be a full http(s) address")
            args["url"] = url
        if name == "wait":
            try:
                args["seconds"] = max(0.0, min(10.0, float(args.get("seconds", 2))))
            except (TypeError, ValueError):
                raise ActionError("'wait': seconds must be a number up to 10") from None
        if name == "switch_tab":
            try:
                args["tab"] = int(args.get("tab"))
            except (TypeError, ValueError):
                raise ActionError("'switch_tab': tab must be a number from TABS") from None
            if not 0 <= args["tab"] < len(snap.tabs):
                raise ActionError(f"'switch_tab': there is no tab {args['tab']}")
        if name == "request_user_input":
            args["field"], args["reason"] = str(args.get("field", ""))[:200], str(args.get("reason", ""))[:300]
            if not args["field"]:
                raise ActionError("'request_user_input': name the field")
        if name == "finish":
            st = str(args.get("status", "")).strip()
            if st not in FINISH_STATUSES:
                raise ActionError(f"'finish': status must be one of {FINISH_STATUSES}")
            args.update(status=st, reason=str(args.get("reason", ""))[:300], evidence=str(args.get("evidence", ""))[:300])
        out.append(Action(name, args))
        if name == "finish":
            break
    return out


class Executor:
    """Runs validated actions against the live page. One per job."""

    def __init__(self, applier: ExternalApplier, cfg: AgentApplyCfg, job: JobPosting, data: ProfileData, profile: str, resume_path: str,
                 start_url: str) -> None:
        self.a, self.cfg, self.job, self.data, self.profile, self.resume = applier, cfg, job, data, profile, resume_path
        self.start_url = start_url
        self.page: Page = applier._active
        self.unknown: dict[str, str] = {}  # field label -> why it could not be filled truthfully
        self.fresh: set[str] = set()  # sites where WE just generated the password
        self.typed_labels: list[str] = []  # field labels filled this job (for the playbook; never values)
        self.entry_clicks: list[str] = []
        self.steps: list[str] = []

    # ---- helpers ------------------------------------------------------------------------- #
    def _allowed(self, url: str) -> bool:
        return guards.host_allowed(url, self.start_url, self.cfg.extra_allowed_domains)

    async def _loc(self, aid: str):
        loc = self.page.locator(f'[data-ag="{aid}"]').first
        if not await self.page.locator(f'[data-ag="{aid}"]').count():
            raise ActionError(f"element {aid} is no longer on the page (it changed): look at the new snapshot")
        return loc

    async def missing_required(self) -> list[str]:
        try:
            return await self.page.evaluate(GATE_JS)
        except Exception:  # noqa: BLE001
            return []

    async def _gate(self) -> None:
        """Do not press Next / Submit while a required field is empty or a validation error is showing."""
        if bad := await self.missing_required():
            raise ActionError("not pressed: required field(s) not filled or invalid: " + "; ".join(bad[:6]) +
                              ". Fill them first (or request_user_input if the profile has no truthful answer).")

    def _email(self) -> str:
        """The email for this site: the stored / configured account's, else SITE_ACCOUNT_EMAIL, else the profile email. Also what the rule filler types."""
        o = self.a.opts
        acc = o.accounts.get(self.page.url) if o.accounts else None
        email = (acc or {}).get("email") or self.a.default_account_email(self.data)
        self.a._account_email = email
        return email

    def _secret(self, placeholder: str) -> str:
        o, url = self.a.opts, self.page.url
        if placeholder == "EMAIL":
            return self._email()
        if placeholder == "PASSWORD":
            acc = o.accounts.get(url) if o.accounts else None
            if not acc:
                raise ActionError("no account is stored for this site, so there is no password to sign in with. If this is a sign-up form use "
                                  "{{NEW_PASSWORD}} instead; otherwise this site needs an existing account.")
            return acc["password"]
        if placeholder == "NEW_PASSWORD":
            if not o.create_accounts or o.accounts is None:
                raise Terminate(ExternalResult("needs_review", "company site requires an account / login (account creation is off for this user) | " + url, url))
            if acc := o.accounts.get(url):
                return acc["password"]  # one account per site
            acc = o.accounts.create(url, self._email())  # saved BEFORE the sign-up form is submitted
            self.fresh.add(site_key(url))
            return acc["password"]
        raise ActionError(f"unknown placeholder {placeholder}")

    # ---- the actions ----------------------------------------------------------------------- #
    async def run(self, act: Action, snap: Snapshot) -> Outcome:
        self.page = self.a._active if self.a._active and not self.a._active.is_closed() else self.page
        self._email()  # keeps the rule filler's account email in step with the site's account
        if act.name not in ("read_email_otp", "open_email_verification_link"):
            self.a.note_action()  # a click may make the site send an email: only mail after it counts (see EmailChallenge)
        return await getattr(self, f"_do_{act.name}")(act.args, snap)

    async def _do_click(self, args: dict, snap: Snapshot) -> Outcome:
        aid = args["id"]
        c = snap.clickable_by_id(aid)
        if c is None:  # an option of a radio / checkbox group: treat as choosing the answer for that field
            return await self._do_fill({"id": aid, "value": "{{ANSWER}}"}, snap)
        label = c["label"]
        if why := guards.click_blocked(label):
            raise ActionError("refused: " + why)
        if c["kind"] == "link" and c.get("href") and not c["href"].startswith(("#", "javascript:", "mailto:", "tel:")):
            if not self._allowed(urljoin(self.page.url, c["href"])):
                raise ActionError(f"refused: '{label[:40]}' leads outside the company's site ({urljoin(self.page.url, c['href'])[:60]})")
        if guards.SUBMITTING_RX.match(label):
            await self._gate()
        loc = await self._loc(aid)
        before = set(self.page.context.pages)
        if re.search(r"auto.?fill|resume|\bcv\b|upload|attach|select (a )?file", label, re.I):
            self.a._resume_for_chooser = self.resume
            await self.a._click_choosing_resume(self.page, self.page.locator(f'[data-ag="{aid}"]'))
        else:
            await loc.scroll_into_view_if_needed(timeout=3000)
            await loc.click(timeout=8000)
        await self.page.wait_for_timeout(1200)
        self.page = await self.a._follow_new_tab(self.page, before)
        if not self.typed_labels:
            self.entry_clicks.append(label)
        self.steps.append(f"click '{label[:50]}'")
        if not self._allowed(self.page.url):
            await self._leave_offsite()
        return Outcome(f"clicked '{label[:50]}'", changed=True)

    async def _leave_offsite(self) -> None:
        url = self.page.url
        if len(self.page.context.pages) > 1 and self.page is not self.a._active:
            await self.page.close()
        else:
            try:
                await self.page.go_back(timeout=8000)
            except Exception:  # noqa: BLE001
                pass
        self.page = self.a._active if not self.a._active.is_closed() else next(iter(self.page.context.pages), self.page)
        raise ActionError(f"that led to {guards.host_of(url)}, outside the company's site: it was left again. Do not use that control.")

    async def _do_fill(self, args: dict, snap: Snapshot) -> Outcome:
        aid, value = args["id"], args.get("value", "{{ANSWER}}")
        f = snap.field_by_id(aid)
        if f is None:
            c = snap.clickable_by_id(aid)
            raise ActionError(f"[{aid}] is a {c['kind'] if c else 'control'} ('{c['label'][:30] if c else ''}'): use click")
        label = (f.get("label") or f.get("name") or "").strip()
        if guards.SENSITIVE_RX.search(f"{label} {f.get('name', '')}"):
            raise ActionError(f"'{label[:50]}' asks for payment / bank / government-ID details: it is never filled. Leave it empty.")
        if f["type"] == "file":
            raise ActionError(f"[{aid}] is a file upload: use upload_resume")
        typ = f["type"]
        ph = PLACEHOLDER_RX.fullmatch(value.strip()) if isinstance(value, str) else None
        if typ == "password":
            if not ph or ph.group(1) not in ("PASSWORD", "NEW_PASSWORD"):
                raise ActionError("a password field takes only {{PASSWORD}} (existing account) or {{NEW_PASSWORD}} (registering). Never type any other password.")
            self.a._pw = self._secret(ph.group(1))
            self.typed_labels.append(label)
            if not await self._type_password(aid, f):
                raise ActionError("could not type into the password field")
            self.steps.append(f"fill '{label[:40]}' with the account password")
            return Outcome(f"typed the account password into '{label[:40]}'")
        elif ph and ph.group(1) == "EMAIL":
            loc = await self._loc(aid)
            await loc.fill(self._email())
            self.typed_labels.append(label)
            self.steps.append(f"fill '{label[:40]}' with the account email")
            return Outcome(f"filled '{label[:40]}' with your email")
        elif ph and ph.group(1) == "OTP":
            await self._type_email_code(aid)
            self.typed_labels.append(label)
            self.steps.append(f"fill '{label[:40]}' with the code from the email")
            return Outcome(f"typed the code from your email into '{label[:40]}' (the value is hidden)")
        elif ph and ph.group(1) in ("PASSWORD", "NEW_PASSWORD"):
            raise ActionError("a password placeholder can only go into a password field")
        if typ == "checkbox" and not f.get("group"):
            return await self._do_check({"id": aid, "checked": True}, snap)
        await self._loc(aid)
        missing = await self.a._fill_fields(self.page, [f], self.job, self.data, self.profile, self.resume)
        if missing:
            self.unknown[label] = missing[0]
            raise ActionError(f"'{label[:60]}' has no truthful answer in the candidate's profile; do not guess. "
                              "If it is required, use request_user_input; otherwise leave it.")
        self.typed_labels.append(label)
        self.steps.append(f"fill '{label[:40]}'")
        return Outcome(f"filled '{label[:40]}' from the profile")

    async def _type_password(self, aid: str, f: dict) -> bool:
        """Type the stored / generated password (a secret the model never sees) into a password field."""
        try:
            loc = await self._loc(aid)
            await loc.fill(self.a._pw)
            return True
        except ActionError:
            raise
        except Exception:  # noqa: BLE001
            return False

    async def _do_select(self, args: dict, snap: Snapshot) -> Outcome:
        return await self._do_fill(args, snap)

    async def _do_check(self, args: dict, snap: Snapshot) -> Outcome:
        aid, want = args["id"], args.get("checked", True)
        f = snap.field_by_id(aid)
        if f is None:
            raise ActionError(f"[{aid}] is not a checkbox")
        label = (f.get("label") or f.get("name") or "").strip()
        if f.get("group") or f["type"] == "radio":  # which option is a FACT: the profile decides, not the model
            return await self._do_fill({"id": aid, "value": "{{ANSWER}}"}, snap)
        if f["type"] != "checkbox":
            raise ActionError(f"[{aid}] is not a checkbox")
        loc = await self._loc(aid)
        if not want:
            await loc.uncheck(timeout=4000)
            return Outcome(f"unticked '{label[:40]}'")
        required = bool(f.get("required"))
        if guards.MARKETING_RX.search(label) and not required:
            return Outcome(f"left '{label[:40]}' unticked (optional marketing / alert opt-in)")
        if not required and not CONSENT_RX.search(label):
            return Outcome(f"left '{label[:40]}' unticked (only mandatory consents are ticked)")
        await self.a._check_option(self.page, f["options"][0]["id"])
        self.typed_labels.append(label)
        self.steps.append(f"tick consent '{label[:40]}'")
        return Outcome(f"ticked '{label[:40]}'")

    async def _do_upload_resume(self, args: dict, snap: Snapshot) -> Outcome:
        aid = args["id"]
        f = snap.field_by_id(aid)
        if f is None or f["type"] != "file":
            raise ActionError(f"[{aid}] is not a file upload")
        if not (self.resume and Path(self.resume).exists()):
            raise ActionError("there is no CV file for this user to upload")
        await self._loc(aid)
        missing = await self.a._fill_fields(self.page, [f], self.job, self.data, self.profile, self.resume)
        if missing:
            raise ActionError(f"cannot fill '{(f.get('label') or '')[:40]}': {missing[0]}")
        self.steps.append("upload the resume")
        return Outcome("attached your CV")

    async def _do_press(self, args: dict, snap: Snapshot) -> Outcome:
        key = args["key"]
        if key == "Enter":
            await self._gate()
        await self.page.keyboard.press(key)
        await self.page.wait_for_timeout(800)
        return Outcome(f"pressed {key}", changed=key == "Enter")

    async def _do_goto(self, args: dict, snap: Snapshot) -> Outcome:
        url = args["url"]
        if not self._allowed(url):
            raise ActionError(f"refused: {guards.host_of(url)} is not this job's site or a known application system")
        await self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        self.steps.append(f"open {guards.host_of(url)}")
        return Outcome(f"opened {url[:70]}", changed=True)

    async def _do_wait(self, args: dict, snap: Snapshot) -> Outcome:
        await self.page.wait_for_timeout(int(args["seconds"] * 1000))
        return Outcome(f"waited {args['seconds']:g}s")

    async def _do_switch_tab(self, args: dict, snap: Snapshot) -> Outcome:
        pages = [p for p in self.page.context.pages if not p.is_closed()]
        target = pages[args["tab"]]
        if not self._allowed(target.url):
            raise ActionError(f"refused: tab {args['tab']} is outside the company's site")
        await target.bring_to_front()
        self.a._active = self.page = target
        return Outcome(f"switched to tab {args['tab']}", changed=True)

    async def _type_email_code(self, aid: str | None) -> None:
        """Read the newest one-time code from the mailbox (mail after the action that sent it) and type it. Stops the job, never guesses, on failure."""
        if not self.a._wall_since:
            self.a._wall_since = self.a._job_started - 5  # the model asked for it late: any mail of THIS job counts, nothing older
        await self.a._otp_wall(self.page)  # tags the code box(es), also for pages split into one box per digit
        code, why = await self.a._read_otp(self.page, self.job, self.page.url)
        if why:
            raise Terminate(await self.a._needs_review(self.job, self.page.url, why))
        if aid and not await self.page.locator("[data-otp-box]").count():
            await (await self._loc(aid)).fill(code)
        elif await self.page.locator("[data-otp-box]").count():
            await self.a._type_otp(self.page, code)
        else:
            raise ActionError("there is no code box on this page")
        self.a._wall_since = 0.0

    async def _do_read_email_otp(self, args: dict, snap: Snapshot) -> Outcome:
        await self._type_email_code(args.get("id"))
        self.steps.append("read the code from the email and typed it")
        return Outcome("typed the code from your email (the value is hidden); now press the button that confirms it")

    async def _do_open_email_verification_link(self, args: dict, snap: Snapshot) -> Outcome:
        if not self.a._wall_since:
            self.a._wall_since = self.a._job_started - 5
        if not await self.a._verify_by_gmail(self.page, self.page.url, self.job):
            raise Terminate(await self.a._needs_review(
                self.job, self.page.url, "the site wants the email verified: no verification email from the site could be read (is your mailbox connected? "
                                         "Edit user, Connect Gmail) - open it by hand, then run again"))
        self.page = self.a._active
        self.steps.append("opened the verification link from the email")
        return Outcome("opened the verification link from your email in a new tab; the page was read again", changed=True)

    async def _do_request_user_input(self, args: dict, snap: Snapshot) -> Outcome:
        fld, why = args["field"], args["reason"]
        qa = self.a.qa
        if qa.is_linkedin(self.job) and qa.cfg.ask_user:  # the same "Needs your input" inbox the LinkedIn flow uses
            q = Question(fld, "text", [])
            if qa.repo.add_pending(self.profile, "linkedin", self.job.to_dict(), fld, q.input_type, [], qa.cache_key(q)):
                pass
        raise Terminate(await self.a._needs_review(self.job, self.page.url, f"could not answer required field(s): {fld[:80]}"
                                                   + (f" ({why[:120]})" if why else "")))
