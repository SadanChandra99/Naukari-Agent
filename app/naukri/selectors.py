"""ALL Naukri selectors live here. When the site changes, fix them here (or in the YAML override).

Each key maps to an ordered list of fallback selectors; the first one that matches wins.
 * Keys starting with `card_`, `detail_` or `listing_` are plain CSS (they are applied to HTML snapshots
   with BeautifulSoup, so Playwright-only syntax like :has-text() will NOT work there).
 * All other keys are used live through Playwright and may use `text=`, `:has-text()`, etc.

Override without touching code: create config/selectors.override.yaml, e.g.
    login_username:
      - "input#my-new-id"
Overrides are *prepended* to the defaults (so they win but old fallbacks still work).
These defaults are best-effort and WILL drift - expect to tune them after the first headed run.
"""
from __future__ import annotations

import logging
from pathlib import Path

import yaml

log = logging.getLogger(__name__)

SELECTORS: dict[str, list[str]] = {
    # ---------------- login / session ----------------
    "login_username": ["input#usernameField", "input[placeholder*='Email' i]", "input[type='text'][name*='user' i]"],
    "login_password": ["input#passwordField", "input[type='password']"],
    "login_submit": ["button[type='submit']:has-text('Login')", "button.loginButton", "button[type='submit']"],
    "logged_in_marker": [".nI-gNb-drawer__icon", ".nI-gNb-drawer", "img.nI-gNb-icon-img", "a[href*='/mnjuser/profile']",
                         "div.view-profile-wrapper"],
    "captcha": ["iframe[src*='recaptcha']", "iframe[src*='captcha']", "div.g-recaptcha", "[class*='captcha' i]"],
    "otp": ["input[placeholder*='OTP' i]", "input[name*='otp' i]", "text=Enter OTP", "text=Verify OTP"],
    "access_denied": ["text=Access Denied", "text=You have been blocked", "text=Too many requests"],

    # ---------------- registration / profile building (best-effort; tune after a headed run) ----------------
    "reg_url_hint": ["a:has-text('Register')", "a[href*='registration']"],
    "reg_name": ["input#name", "input[placeholder*='full name' i]", "input[name='name']"],
    "reg_email": ["input#email", "input[placeholder*='email' i]", "input[type='email']"],
    "reg_password": ["input#password", "input[type='password']"],
    "reg_mobile": ["input#mobile", "input[placeholder*='mobile' i]", "input[type='tel']"],
    "reg_experienced": ["div:has-text(\"I'm experienced\")", "text=I'm experienced", "[data-value='experienced']"],
    "reg_resume_input": ["input[type='file']"],
    "reg_submit": ["button:has-text('Register now')", "button:has-text('Register')", "button[type='submit']"],
    "emp_add": ["#lazyEmployment span.add", "#lazyEmployment .addBtn", "#lazyEmployment a:has-text('Add employment')", "a:has-text('Add employment')"],
    "emp_designation": ["input#designationSugg", "input[placeholder*='designation' i]"],
    "emp_company": ["input#organizationSugg", "input[placeholder*='organization' i]", "input[placeholder*='company' i]"],
    "emp_current_yes": ["label:has-text('Yes')", "input[value='true'] + label"],
    "emp_description": ["textarea#description", "textarea[name='description']", "textarea"],
    "emp_save": ["button:has-text('Save')", "button[type='submit']"],
    "edu_add": ["#lazyEducation span.add", "#lazyEducation a:has-text('Add education')", "a:has-text('Add education')"],
    "edu_degree": ["input#degreeSugg", "input[placeholder*='degree' i]"],
    "edu_institute": ["input#instituteSugg", "input[placeholder*='institute' i]", "input[placeholder*='university' i]"],
    "edu_year": ["input[placeholder*='passing' i]", "input[name*='year' i]"],
    "edu_save": ["button:has-text('Save')", "button[type='submit']"],
    "profile_strength": ["[class*='progress' i] [class*='percent' i]", "span.progress-text", "[class*='profile-completion' i]"],

    # ---------------- profile page ----------------
    "headline_edit_icon": ["#lazyResumeHead span.edit.icon[aria-label*='headline' i]", "#lazyResumeHead span.edit.icon", "#lazyResumeHead .edit", "div.resumeHeadline span.edit",
                           # newer profile page layout (served to some accounts): pencil is a role=button span in #resumeHeadline
                           "#resumeHeadline [aria-label*='headline' i]", "[aria-label*='edit resume headline' i]"],
    "headline_textarea": ["textarea#resumeHeadlineTxt", "textarea[name='resumeHeadline']", "#resumeHeadlineForm textarea",
                      "form#resumeHeadline textarea", "textarea#FIELD_GPT_TEXTAREA_EDIT"],
    "headline_save": ["form button.btn-dark-ot[type='submit']", "button[type='submit']:has-text('Save')", "button:has-text('Save')"],
    "summary_edit_icon": ["#lazyProfileSummary span.edit.icon", "#lazyProfileSummary .edit", "div.profileSummary span.edit",
                          "#profileSummary [aria-label*='profile summary' i]", "[aria-label*='edit profile summary' i]"],
    "summary_textarea": ["textarea#profileSummaryTxt", "textarea[name='profileSummary']", "#profileSummaryForm textarea",
                     "form#profileSummary textarea", "textarea#FIELD_GPT_TEXTAREA_EDIT"],
    "summary_save": ["form button.btn-dark-ot[type='submit']", "button[type='submit']:has-text('Save')", "button:has-text('Save')"],
    "skills_edit_icon": ["#lazyKeySkills span.edit.icon", "#lazyKeySkills .edit", "div.widgetHead:has-text('Key skills') .edit",
                         "#keySkills [aria-label*='key skills' i]", "[aria-label*='edit key skills' i]"],
    "skills_input": ["input#keySkillSugg", "input[placeholder*='skill' i]"],
    "skill_suggestion": ["div.sugTouple", ".suggestor-box li", "ul[role='listbox'] li"],
    "skill_chip": [".chip", "div.skillChip", "#keySkillsForm .chip"],
    "skill_chip_remove": [".chip .icon-close", ".chip i.close", ".chip span.remove", ".chip .cross"],
    "skills_save": ["#saveKeySkills", "button:has-text('Save')"],
    "resume_file_input": ["input#attachCV", "#lazyAttachCV input[type='file']"],
    "job_desc_textarea": ["textarea#jobDescription", "textarea[name='jobDescription']"],
    "save_success": ["text=successfully uploaded", "text=Saved", "text=updated successfully", ".toast-success", ".success"],

    # ---------------- job page / apply ----------------
    "apply_button": ["button#apply-button", "button.apply-button", "button:text-is('Apply')"],
    "apply_external_button": ["button#company-site-button", "button:has-text('Apply on company site')",
                              "a:has-text('Apply on company site')"],
    "already_applied": ["button#already-applied", "button:text-is('Applied')", "div:text-is('Applied')",
                        "span:text-is('Applied')", "text=You have already applied"],
    "apply_success": ["text=You have successfully applied", "text=Applied successfully", "div.apply-status-header.green",
                      "text=Application Submitted"],

    # chatbot / questionnaire drawer
    "chatbot_container": ["div[class*='chatbot_DrawerContentWrapper']", "div.chatbot_MessageContainer", "div[id*='_chatbotContainer']"],
    "chatbot_bot_message": ["div.botMsg span", "div.botMsg", "div[class*='botItem'] span"],
    "chatbot_radio_option": ["div.ssrc__radio-btn-container label", "label.ssrc__label", "div[class*='radio'] label"],
    "chatbot_chip": ["div.chatbot_Chip", "div[class*='chatbot_Chip']", "div.chipsContainer .chip"],
    "chatbot_checkbox": ["div.mcc__checkbox-container label", "label.mcc__label", "div[class*='checkbox'] label"],
    "chatbot_select": ["select", "div.dropdownContainer"],
    "chatbot_text_input": ["div.textArea[contenteditable='true']", "div[contenteditable='true']", "input[type='text']",
                           "input[type='number']", "textarea"],
    "chatbot_send": ["div.sendMsg", "button.sendMsg", "button:has-text('Save')", "button:has-text('Submit')"],
    "chatbot_skip": ["button:has-text('Skip')"],
    # The Save/send control is a <div class="sendMsg"> inside <div class="send disabled"> until the step is valid.
    "chatbot_send_enabled": ["div.send:not(.disabled) div.sendMsg", "div[class~='send']:not([class~='disabled']) .sendMsg"],
    "chatbot_later_chip": ["[class*='chatbot_Chip']:has-text(\"I'll do it later\")", "span:text-is(\"I'll do it later\")"],
    "chatbot_upload_error": ["text=File upload was unsuccessful", "text=Please try again"],

    # early access (mnjuser/recommended-earjobs): cards have no job page, only a "Share interest" button
    "early_card_live": ["div.cust-job-tuple.listing-s2j-tuple"],
    "early_share_button": ["button:has-text('Share interest')", "button.unshared"],
    "early_card": ["div.cust-job-tuple.listing-s2j-tuple"],
    "chatbot_file_input": ["input.chatbot_Uploader", "input[type='file'][accept*='pdf' i]", "input[type='file'][accept*='doc' i]"],

    # NVites (recruiter invitations) at /mnjuser/inbox: list on the left, detail pane with Apply / Not interested
    "nvite_card_live": [".inbox-job-card"],
    "nvite_apply": ["button.apply-btn", "button:has-text('Share interest')"],
    "nvite_applied_label": ["button.apply-btn:has-text('Applied')", "text=You have applied", "text=Applied"],

    # ---------------- search results (CSS only; parsed from HTML) ----------------
    "card_nvite": [".inbox-job-card"],
    "card_nvite_title": [".job-card .title"],
    "card_nvite_loc": [".job-card .job-location"],
    "card_nvite_exp": [".job-card .experience"],
    "card_nvite_sal": [".job-card .salary"],
    "card_nvite_company": [".company-card"],
    "card": [".srp-jobtuple-wrapper", "div.cust-job-tuple", "article.jobTuple"],
    "card_title": ["a.title"],
    "card_company": ["a.comp-name", ".subTitle", ".companyInfo a"],
    "card_exp": ["span.expwdth", ".exp-wrap span", "li.experience span"],
    "card_salary": [".sal-wrap span", "span.sal", "li.salary span"],
    "card_location": [".loc-wrap span", "span.locWdth", "li.location span"],
    "card_skills": ["ul.tags-gt li", ".tags li", "ul.tags li"],
    "card_posted": ["span.job-post-day", ".job-post-day"],
    "card_desc": [".job-desc", "span.job-desc"],

    # ---------------- job detail page (CSS only; parsed from HTML) ----------------
    "detail_title": ["h1.styles_jd-header-title__rZwM1", "h1[class*='jd-header-title']", "h1"],
    "detail_company": ["div[class*='jd-header-comp-name'] a", "a[class*='comp-name']"],
    "detail_desc": ["section[class*='job-desc-container']", "div[class*='JDC__dang-inner-html']", ".job-desc"],
    "detail_skills": ["div[class*='key-skill'] a", "a.chip", ".key-skill a"],
    "detail_meta": ["div[class*='other-details'] div", ".other-details div"],
    "detail_exp": ["span[class*='styles_jhc__exp']", ".exp span"],
    "detail_salary": ["span[class*='styles_jhc__salary']", ".salary span"],
    "detail_location": ["span[class*='styles_jhc__location']", ".location span"],
    "detail_posted": ["span[class*='stat'] span", ".job-stats span"],
}


def load_overrides(path: str | Path = "config/selectors.override.yaml") -> None:
    p = Path(path)
    if not p.exists():
        return
    for key, vals in (yaml.safe_load(p.read_text(encoding="utf-8")) or {}).items():
        vals = [vals] if isinstance(vals, str) else list(vals or [])
        SELECTORS[key] = vals + [v for v in SELECTORS.get(key, []) if v not in vals]
        log.info("selector override applied: %s", key)


def sel(key: str) -> list[str]:
    try:
        return SELECTORS[key]
    except KeyError as e:
        raise KeyError(f"unknown selector key '{key}'") from e


load_overrides()
