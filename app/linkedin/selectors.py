"""LinkedIn selectors. Registered into the shared selector table (prefix `li_`), so the generic find()/exists() helpers work.

Keys starting with `li_card_` / `li_detail_` are plain CSS parsed from HTML snapshots (BeautifulSoup): no Playwright-only syntax there.
Override or extend without touching code: config/selectors.linkedin.override.yaml
    li_easy_apply_button:
      - "button.my-new-class"
Overrides are prepended to the defaults. These defaults are best-effort and WILL drift: tune them after the first headed run.
"""
from __future__ import annotations

import logging
from pathlib import Path

import yaml

from app.naukri import selectors as _shared

log = logging.getLogger(__name__)

LINKEDIN: dict[str, list[str]] = {
    # ---- login / session ----
    # Checked against the live login page (Dec 2026): ids are random per load, the email box is type=email autocomplete="username webauthn", the
    # button is type=button whose label sits in a <span> with the exact text "Sign in" (and "Sign in with Microsoft/Apple" buttons sit before it, so a loose :has-text would hit those).
    "li_login_username": ["input[autocomplete*='username' i]", "input[type='email']", "input#username", "input[name='session_key']"],
    "li_login_password": ["input[autocomplete='current-password']", "input[type='password']", "input#password", "input[name='session_password']"],
    "li_login_submit": ["button >> text=/^\\s*Sign in\\s*$/", "button[type='submit'][data-litms-control-urn*='login-submit']", "button[type='submit']:not(:has-text('with'))"],
    "li_login_form": ["input[type='password']", "a[href*='/signup']", "a[href*='/login']"],  # anything only a signed-out page shows
    "li_login_error": ["#error-for-password", "#error-for-username", "div[role='alert']", ".form__label--error"],
    # Signed-in pages link to these; they do not depend on LinkedIn's hashed class names (which change on every release).
    "li_logged_in_marker": ["a[href*='/mynetwork/']", "a[href*='/messaging/']", "a[href*='/notifications/']", "nav.global-nav", "#global-nav", "div.global-nav__me"],
    "li_challenge": ["input[name='pin']", "#captcha-internal", "iframe[src*='captcha']", "text=/quick security check/i",
                     "text=/let.s do a quick/i", "text=/verify your identity/i", "text=/enter the code/i", "text=/two-step verification/i"],
    # Headings only: the bare phrases also appear inside job descriptions and page footers, which falsely stopped runs for 6 hours.
    "li_restricted": ["h1:text-matches('(unusual activity|account.{0,20}restricted|temporarily restricted)', 'i')",
                      "h2:text-matches('(unusual activity|account.{0,20}restricted|temporarily restricted)', 'i')"],
    # ---- search results (CSS, parsed from HTML) ----
    "li_card": ["li[data-occludable-job-id]", "div.job-card-container[data-job-id]", "li.jobs-search-results__list-item", "div.base-card[data-entity-urn*='jobPosting']"],
    "li_card_title": ["a.job-card-list__title", "a.job-card-container__link strong", "a.job-card-container__link", "h3.base-search-card__title"],
    "li_card_company": [".job-card-container__primary-description", ".artdeco-entity-lockup__subtitle", "h4.base-search-card__subtitle"],
    "li_card_location": [".job-card-container__metadata-item", ".artdeco-entity-lockup__caption", "span.job-search-card__location"],
    "li_card_posted": ["time", ".job-card-container__footer-item time", "span.job-search-card__listdate"],
    "li_card_badge_easy": ["li-icon[type='linkedin-bug']", ".job-card-container__apply-method", "span:contains('Easy Apply')"],
    "li_card_applied": [".job-card-container__footer-job-state", "span.job-card-container__applied"],
    # ---- job detail (CSS) ----
    "li_detail_title": ["h1.t-24", "h1.job-details-jobs-unified-top-card__job-title", "h1"],
    "li_detail_company": [".job-details-jobs-unified-top-card__company-name a", ".job-details-jobs-unified-top-card__company-name", ".topcard__org-name-link"],
    "li_detail_meta": [".job-details-jobs-unified-top-card__primary-description-container", ".job-details-jobs-unified-top-card__tertiary-description-container"],
    "li_detail_description": ["#job-details", "div.jobs-description__content", "div.jobs-box__html-content", "div.show-more-less-html__markup"],
    "li_detail_apply": ["button.jobs-apply-button", "a.jobs-apply-button", "div.jobs-apply-button--top-card button", "button[aria-label*='Apply']", "a[aria-label*='Apply']"],
    "li_detail_pills": [".job-details-fit-level-preferences button", ".job-details-jobs-unified-top-card__job-insight span"],
    # ---- results list / detail (live, Playwright) ----
    "li_results_list": ["div.jobs-search-results-list", "ul.jobs-search__results-list", "div.scaffold-layout__list"],
    "li_apply_button": ["button.jobs-apply-button", "a.jobs-apply-button", "div.jobs-apply-button--top-card button", "button[aria-label^='Easy Apply']",
                        "a[aria-label='Apply on company website']", "button[aria-label='Apply on company website']",
                        "button[aria-label*='Apply' i]:visible", "a[aria-label*='Apply' i]:visible", "button[aria-label^='Applied']"],
    "li_applied_banner": ["text=/Applied \\d+ (minute|hour|day|week|month)s? ago/i", "span.artdeco-inline-feedback--success", "text=/^\\s*Applied\\s*$/"],
    "li_limit_banner": ["text=/reached the Easy Apply limit/i", "text=/daily (Easy Apply )?limit/i", "text=/application limit/i"],
    "li_no_longer": ["text=/no longer accepting applications/i", "text=/job is no longer available/i"],
    # ---- Easy Apply modal ----
    "li_modal": ["dialog[data-testid='dialog'][open]", "dialog[open]", "div.jobs-easy-apply-modal", "div[data-test-modal-id='easy-apply-modal']", "div[role='dialog'][aria-labelledby*='easy-apply' i]", "div[role='dialog']"],
    "li_modal_next": ["button[aria-label='Continue to next step']", "button[data-easy-apply-next-button]", "button:has-text('Next')"],
    "li_modal_review": ["button[aria-label='Review your application']", "button:has-text('Review')"],
    "li_modal_submit": ["button[aria-label='Submit application']", "button:has-text('Submit application')"],
    "li_modal_done": ["button:has-text('Done')", "button[aria-label='Dismiss']"],
    "li_modal_dismiss": ["button[aria-label='Dismiss']", "button.artdeco-modal__dismiss"],
    "li_modal_discard": ["button[data-control-name='discard_application_confirm_btn']", "button:has-text('Discard')"],
    "li_modal_error": [".artdeco-inline-feedback--error", "[data-test-form-element-error-messages]", ".fb-dash-form-element__error-field"],
    "li_modal_success": ["text=/application (was )?sent/i", "text=/your application was sent/i", "h3:has-text('Application sent')"],
    "li_resume_selected": [".jobs-document-upload-redesign-card__container--selected", "[class*='resume' i][aria-checked='true']", "input[type='radio'][name*='resume' i]:checked"],
    "li_follow_company": ["input#follow-company-checkbox", "label[for='follow-company-checkbox']"],
    # ---- external hand-off ----
    "li_leave_continue": ["button:has-text('Continue')", "a:has-text('Continue')"],
}


def load_overrides(path: str | Path = "config/selectors.linkedin.override.yaml") -> None:
    p = Path(path)
    if not p.exists():
        return
    for key, vals in (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).items():
        vals = [vals] if isinstance(vals, str) else list(vals or [])
        LINKEDIN[key] = vals + [v for v in LINKEDIN.get(key, []) if v not in vals]
        log.info("linkedin selector override applied: %s", key)


def register() -> None:
    load_overrides()
    _shared.SELECTORS.update(LINKEDIN)


register()
