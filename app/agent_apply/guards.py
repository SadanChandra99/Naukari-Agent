"""Safety rules, enforced in code. Pure functions (no browser, no LLM) so they are easy to test."""
from __future__ import annotations

import re
from urllib.parse import urlparse

# Fields the agent never fills: payment details and government / bank identifiers. The job goes to needs_review instead.
SENSITIVE_RX = re.compile(
    r"credit ?card|debit ?card|card ?(number|no\b)|\bcvv\b|\bcvc\b|security code|expir(y|ation) date|bank ?(account|details|name)|account ?(number|no\b)|"
    r"\bifsc\b|routing number|\biban\b|\bswift (code|bic)\b|aadhaar|aadhar|passport ?(no\b|number|#)|social security|\bssn\b|"
    r"national (id|insurance|identity) ?(no\b|number|card)|driv(ing|er'?s?) licen[cs]e ?(no\b|number)|tax id|\bpan\b(?!\s*[- ]\s*india)|\bupi\b|"
    r"payment (details|method|information|card)|billing (address|details|information)", re.I)
# Optional demographic / EEO questions: only "prefer not to say" style answers (or what the user's own profile states) are allowed.
DEMOGRAPHIC_RX = re.compile(r"gender|race|ethnic|veteran|disabilit|sexual orientation|religio|caste|marital|pronoun|transgender", re.I)
DECLINE_RX = re.compile(r"prefer not|decline|do not wish|don'?t wish|not to (say|disclose|answer)|rather not|choose not", re.I)
# Optional marketing / alert opt-ins are never ticked.
MARKETING_RX = re.compile(r"newsletter|marketing|promotion|offers?\b|job alerts?|subscribe|updates? (about|from|on)|communications? from|"
                          r"third[- ]part(y|ies)|partners?\b|sms|whatsapp|talent (community|network|pool)|keep me (informed|posted)", re.I)
# Controls the agent never presses: they leave, delete or change something that is not part of applying.
DESTRUCTIVE_RX = re.compile(r"\b(delete|deactivate|unsubscribe|withdraw|remove (my )?(account|profile|application)|close (my )?account|"
                            r"cancel (my )?(application|account|subscription)|log ?out|sign ?out|reset (all|everything)|clear (all|form))\b", re.I)
SOCIAL_LOGIN_RX = re.compile(r"(apply|sign|log|continue|register)\s*(in|up)?\s*(with|using|via|through)\s+(google|linkedin|facebook|apple|microsoft|github|"
                             r"indeed|twitter|x\b|yahoo|sso)|^\s*(google|linkedin|facebook|apple|microsoft)\s*$", re.I)
SUBMITTING_RX = re.compile(r"^\s*(submit( application)?|apply( now| for this job)?|send application|finish|complete application|next|continue|"
                           r"save and continue|review( application)?|create( an)? account|sign ?up|register( now)?|join( now)?|sign ?in|log ?in|login|"
                           r"proceed|done|confirm)\s*[>›»→]*\s*$", re.I)
KEYS = {"Enter", "Tab", "Escape", "ArrowDown", "ArrowUp"}

# Sites an application legitimately passes through besides the employer's own domain: applicant-tracking systems, sign-in and CDN hosts.
KNOWN_DOMAINS = (
    "greenhouse.io", "lever.co", "myworkdayjobs.com", "workday.com", "myworkdaysite.com", "ashbyhq.com", "smartrecruiters.com", "icims.com",
    "taleo.net", "oraclecloud.com", "successfactors.com", "successfactors.eu", "jobvite.com", "bamboohr.com", "recruitee.com", "workable.com",
    "breezy.hr", "zohorecruit.com", "zoho.in", "zoho.com", "freshteam.com", "darwinbox.in", "darwinbox.com", "keka.com", "pinpointhq.com",
    "teamtailor.com", "personio.de", "personio.com", "applytojob.com", "jazz.co", "paylocity.com", "ultipro.com", "adp.com", "dayforcehcm.com",
    "accounts.google.com", "gstatic.com", "googleapis.com", "google.com", "recaptcha.net", "hcaptcha.com", "cloudflare.com", "cloudfront.net",
    "okta.com", "auth0.com", "microsoftonline.com", "live.com", "akamaihd.net", "fastly.net", "typekit.net", "jsdelivr.net", "cdnjs.cloudflare.com")
_SECOND_LEVEL = {"co", "com", "org", "net", "gov", "ac", "edu", "ltd"}


def registrable(host: str) -> str:
    """'jobs.acme.co.in' -> 'acme.co.in', 'careers.acme.com' -> 'acme.com' (good enough without a public-suffix list)."""
    parts = [p for p in host.lower().strip(".").split(".") if p]
    if len(parts) <= 2:
        return ".".join(parts)
    if len(parts[-1]) == 2 and parts[-2] in _SECOND_LEVEL:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def host_allowed(url: str, start_url: str, extra: list[str] | tuple[str, ...] = ()) -> bool:
    """May the agent be on / go to this URL? The job's own site (any sub-domain), the known ATS / sign-in / CDN hosts, and the user's extras.
    about:blank, data: and similar (no host) are fine."""
    if urlparse(url).scheme not in ("http", "https"):
        return urlparse(url).scheme in ("about", "data", "blob", "")
    host = host_of(url)
    if not host:
        return True
    own = registrable(host_of(start_url)) if host_of(start_url) else ""
    if own and registrable(host) == own:
        return True
    return any(host == d or host.endswith("." + d) for d in (*KNOWN_DOMAINS, *[e.lower() for e in extra]))


def demographic_value_ok(label: str, value: str, own_value: str = "") -> bool:
    """For an optional demographic question only a 'prefer not to say' answer, or the value the user's own profile states, may be given."""
    if not DEMOGRAPHIC_RX.search(label or ""):
        return True
    return bool(DECLINE_RX.search(value or "")) or (bool(own_value) and (value or "").strip().lower() == own_value.strip().lower())


def click_blocked(label: str) -> str:
    """Why the agent must not press this control ('' = fine)."""
    if DESTRUCTIVE_RX.search(label or ""):
        return f"'{label[:40]}' is not part of applying (it deletes, signs out or cancels something)"
    if SOCIAL_LOGIN_RX.search(label or ""):
        return f"'{label[:40]}': signing in through another service is not used (the agent never hands out other accounts)"
    return ""
