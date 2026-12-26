"""Applicant-tracking-system detection and tiny per-vendor adapters layered on the generic company-site form engine.

The generic engine (app/naukri/external_apply.py) reads any form. Adapters only do the vendor-specific step that comes BEFORE the form
(an 'Apply manually' button, an embedded iframe, a missing /apply path). Unknown sites use the generic engine alone.
"""
from __future__ import annotations

import logging
import re
from urllib.parse import urlparse

from playwright.async_api import Page

log = logging.getLogger(__name__)

VENDORS: dict[str, str] = {
    r"myworkdayjobs\.com|\.wd\d+\.myworkday": "workday", r"greenhouse\.io": "greenhouse", r"lever\.co": "lever", r"ashbyhq\.com": "ashby",
    r"smartrecruiters\.com": "smartrecruiters", r"icims\.com": "icims", r"taleo\.net": "taleo", r"successfactors\.(com|eu)": "successfactors",
    r"jobvite\.com": "jobvite", r"bamboohr\.com": "bamboohr", r"workable\.com": "workable", r"recruitee\.com": "recruitee",
    r"breezy\.hr": "breezy", r"zohorecruit\.|zoho\.com/recruit": "zoho", r"dayforcehcm\.com": "dayforce", r"paylocity\.com": "paylocity",
    r"oraclecloud\.com/hcmUI|\.fa\.[a-z0-9-]+\.oraclecloud\.com": "oracle", r"eightfold\.ai": "eightfold", r"phenom": "phenom",
}


def detect_vendor(url: str, html: str = "") -> str:
    host_path = (urlparse(url).netloc + urlparse(url).path).lower()
    for rx, name in VENDORS.items():
        if re.search(rx, host_path, re.I):
            return name
    if html and re.search(r"boards\.greenhouse\.io|grnhse_iframe", html):
        return "greenhouse"
    return ""


async def pre_form(page: Page, vendor: str) -> str:
    """Vendor-specific step before the generic engine takes over. Returns a note (for the log) or ''."""
    try:
        if vendor == "workday":
            manual = page.locator("[data-automation-id='applyManually'], a:has-text('Apply Manually'), button:has-text('Apply Manually')").first
            if await manual.count():
                await manual.click(timeout=5000)
                await page.wait_for_timeout(2500)
                return "workday: apply manually"
            if apply := page.locator("[data-automation-id='adventureButton'], a[data-automation-id*='apply' i]").first:
                if await apply.count():
                    await apply.click(timeout=5000)
                    await page.wait_for_timeout(2500)
                    return "workday: apply"
        elif vendor == "greenhouse":
            frame = page.locator("iframe#grnhse_iframe, iframe[src*='greenhouse.io']").first
            if await frame.count():
                src = await frame.get_attribute("src")
                if src:
                    await page.goto(src, wait_until="domcontentloaded")
                    return "greenhouse: opened the embedded form"
        elif vendor == "lever":
            if not urlparse(page.url).path.rstrip("/").endswith("/apply"):
                btn = page.locator("a.postings-btn, a:has-text('Apply for this job')").first
                if await btn.count():
                    await btn.click(timeout=5000)
                    await page.wait_for_timeout(2000)
                    return "lever: apply page"
        elif vendor == "smartrecruiters":
            btn = page.locator("button:has-text(\"I'm interested\"), a:has-text(\"I'm interested\")").first
            if await btn.count():
                await btn.click(timeout=5000)
                await page.wait_for_timeout(2000)
                return "smartrecruiters: interested"
    except Exception as e:  # noqa: BLE001 - an adapter failing must never stop the generic engine
        log.info("ats adapter %s skipped: %s", vendor, type(e).__name__)
    return ""
