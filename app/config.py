"""Configuration loading.

Precedence (lowest -> highest):
  1. config.yaml (base)
  2. config.yaml -> environments.<APP_ENV> overlay (local | cloud)
  3. environment variables  NA_<SECTION>__<KEY>=value  (value parsed as YAML)
  4. shortcut env vars (APP_ENV, ACTIVE_PROFILE, LLM_PROVIDER, HEADLESS)

Secrets (passwords, API keys, tokens) are never stored in YAML: the YAML only
names the environment variable to read them from.
"""
from __future__ import annotations

import copy
import logging
import os
import re
from pathlib import Path
from typing import Any, Literal, Mapping

import yaml
from dotenv import dotenv_values, load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.errors import ConfigError


LEGACY_KEYS = ("dry_run", "approved")  # removed features: every run is live. Old config files that still say so are accepted and ignored.


def detect_timezone() -> str:
    """This machine's IANA time zone: $TZ, then /etc/localtime, else UTC (never a hard-coded country)."""
    from zoneinfo import ZoneInfo

    def ok(name: str) -> str:
        try:
            ZoneInfo(name)
            return name
        except Exception:  # noqa: BLE001
            return ""

    if (t := ok(os.environ.get("TZ", "").lstrip(":"))):
        return t
    try:
        real = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in real and (t := ok(real.split("zoneinfo/", 1)[1])):
            return t
    except OSError:
        pass
    try:  # Windows / anything else that has tzlocal installed
        import tzlocal  # type: ignore[import-not-found]

        if (t := ok(str(tzlocal.get_localzone_name()))):
            return t
    except Exception:  # noqa: BLE001
        pass
    return "UTC"


class _Base(BaseModel):
    # extra="forbid" turns typos in config.yaml into loud errors.
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _drop_legacy(cls, data: Any) -> Any:
        if isinstance(data, dict) and any(k in data for k in LEGACY_KEYS):
            data = {k: v for k, v in data.items() if k not in LEGACY_KEYS}
        return data


# --------------------------------------------------------------------------- #
# Schedule
# --------------------------------------------------------------------------- #
class ScheduleCfg(_Base):
    profile_update_interval_minutes: int = Field(720, ge=1)
    job_search_interval_minutes: int = Field(240, ge=1)
    job_apply_interval_minutes: int = Field(120, ge=1)  # used by manual/--once apply; the daemon schedules 'cycle'
    job_cycle_interval_minutes: int = Field(45, ge=1)  # daemon: search -> apply (repeated) every N minutes
    active_hours: list[int] | None = [8, 22]  # [start_hour, end_hour) local time; null = always
    active_days: list[int] = [0, 1, 2, 3, 4, 5, 6]  # Monday=0 .. Sunday=6
    jitter_minutes: int = Field(10, ge=0)  # each run fires at +/- N minutes
    max_runs_per_day: int = Field(12, ge=1)  # per profile, across all task kinds
    timezone: str = ""  # empty = this machine's time zone (detected); the UI offers a picker
    run_on_start: bool = False

    @field_validator("active_hours")
    @classmethod
    def _hours(cls, v: list[int] | None) -> list[int] | None:
        if v is not None and (len(v) != 2 or not all(0 <= h <= 24 for h in v)):
            raise ValueError("active_hours must be [start, end] with hours 0-24")
        return v


# --------------------------------------------------------------------------- #
# Profile update actions
# --------------------------------------------------------------------------- #
class UpdateActions(_Base):
    edit_headline: bool = True
    update_summary: bool = True  # same trailing-'.' toggle as the headline, on the profile summary
    add_skills: bool = False
    remove_skills: bool = False
    reupload_resume: bool = False
    touch_timestamp: bool = True  # fallback: re-save headline unchanged
    complete_profile: bool = False  # fill Naukri's 'pending actions' (e.g. current-job description) from profile data


class ProfileUpdateCfg(_Base):
    actions: UpdateActions = UpdateActions()
    # Rotated in order on every run. Must all be TRUE statements about you.
    headline_variants: list[str] = []
    summary_variants: list[str] = []
    # Only skills that also appear in profile_data.yaml are ever added.
    skills_to_add: list[str] = []
    skills_to_remove: list[str] = []
    # The Naukri profile is refreshed (tiny edit -> "recently updated" for recruiters) BEFORE any run applies to jobs, at most this often,
    # per user. 30 = every 30 min; 0 = before every run. Runs sooner than this just search and apply.
    refresh_every_minutes: int = Field(30, ge=0, le=1440)


# --------------------------------------------------------------------------- #
# Search / apply
# --------------------------------------------------------------------------- #
class SearchCfg(_Base):
    keywords: list[str] = []
    skills: list[str] = []  # extra skills used for matching
    experience_min: float | None = None
    experience_max: float | None = None
    locations: list[str] = []
    salary_min_lpa: float | None = None
    salary_max_lpa: float | None = None
    job_type: list[str] = []  # e.g. ["full time", "permanent"]; only enforced if the job states one
    freshness_days: int | None = 3
    freshness_hours: int | None = None
    # Newest-first ladder: search these windows in order, widening only when nothing relevant is left unapplied.
    freshness_ladder_days: list[int] = [1, 3, 7]
    include_keywords: list[str] = []
    exclude_keywords: list[str] = []  # onboarding adds intern/trainee words only for experienced users (freshers want them)
    company_blacklist: list[str] = []
    company_whitelist: list[str] = []
    whitelist_only: bool = False
    min_match_score: int = Field(70, ge=0, le=100)
    borderline_margin: int = Field(15, ge=0, le=50)  # LLM is consulted within +/- margin of the threshold
    max_applications_per_day: int = Field(15, ge=0)  # 0 = unlimited
    max_applications_per_run: int = Field(5, ge=0)  # 0 = unlimited
    max_cycles_per_run: int = Field(5, ge=1)  # 'all' runs: search -> apply repeated until nothing new is left
    max_jobs_evaluated_per_run: int = Field(30, ge=1)
    results_pages: int = Field(1, ge=1, le=5)
    use_recommended: bool = True
    use_nvites: bool = True  # apply to recruiter invitations (NVites) that pass your hard filters
    apply_on_company_site: bool = True  # follow 'Apply on company site' and fill the employer's form (best effort)
    external_exclude_companies: list[str] = []  # never apply on these companies' own sites
    external_create_accounts: bool = True  # company sites that need an account: sign up / log in with the user's email (password generated + stored per site)
    external_max_attempts: int = Field(2, ge=1, le=5)  # re-open and retry a company-site application this many times
    external_max_steps: int = Field(15, ge=3, le=30)  # pages/steps of one company-site form
    # How company-site forms are filled: "rules" = the built-in form filler only (no AI calls); "agent" = an AI agent drives the page
    # (see docs/AGENT_APPLY.md); "hybrid" = rules first, the agent only takes over when the rules get stuck.
    external_mode: Literal["rules", "agent", "hybrid"] = "hybrid"
    use_early_access: bool = True  # also scan Naukri's 'Early access roles' and share interest
    early_access_share_all: bool = False  # true = click 'Share interest' on EVERY early-access card (match score / experience / salary / freshness filters are skipped; the company blacklist still applies)
    delay_between_applications_seconds: list[int] = [20, 60]
    # ---- LinkedIn (per user; empty lists fall back to the user's own titles / cities) ----
    li_enabled: bool = False  # this user applies on LinkedIn too
    li_keywords: list[str] = []
    li_locations: list[str] = []
    li_work_modes: list[str] = []  # any of: remote, hybrid, on-site (empty = any)
    li_experience_levels: list[str] = []  # any of: internship, entry, associate, mid-senior, director, executive (empty = derive from years)
    li_easy_apply: bool = True  # apply with LinkedIn's built-in Easy Apply form
    li_external_apply: bool = True  # follow "Apply" to the employer's / ATS site and fill it in
    li_update_profile: bool = False  # refresh the LinkedIn headline (trailing "." toggled) before applying; OFF = LinkedIn stays read-only
    li_max_applications_per_day: int = Field(15, ge=0)  # 0 = unlimited
    li_max_applications_per_run: int = Field(5, ge=0)
    li_max_jobs_evaluated_per_run: int = Field(25, ge=1)  # every job read is a page load; LinkedIn answers bursts with HTTP 429
    li_pages: int = Field(2, ge=1, le=5)  # result pages per title+city; page 2 is only read when page 1 was full
    li_titles_per_run: int = Field(4, ge=1, le=15)  # titles searched in one run; the rest are rotated in on the next runs
    li_create_accounts: bool = False  # employer sites that need an account: only with the user's explicit opt-in (never the LinkedIn password)
    li_skip_sites: list[str] = []  # never fill forms on these employer sites / ATS vendors (host or vendor name, e.g. "workday")


# --------------------------------------------------------------------------- #
# LLM
# --------------------------------------------------------------------------- #
class ProviderCfg(_Base):
    base_url: str = ""
    model: str = ""
    api_key_env: str = ""


def _ollama() -> ProviderCfg:
    return ProviderCfg(base_url="http://localhost:11434", model="llama3.1:8b")


def _groq() -> ProviderCfg:
    return ProviderCfg(base_url="https://api.groq.com/openai/v1", model="llama-3.1-8b-instant",
                       api_key_env="GROQ_API_KEY")


def _gemini() -> ProviderCfg:
    return ProviderCfg(base_url="https://generativelanguage.googleapis.com", model="gemini-flash-latest",
                       api_key_env="GEMINI_API_KEY")


def _compat() -> ProviderCfg:
    return ProviderCfg(base_url="http://localhost:1234/v1", model="local-model",
                       api_key_env="OPENAI_COMPAT_API_KEY")


def _openai() -> ProviderCfg:  # a preset over the OpenAI-compatible client
    return ProviderCfg(base_url="https://api.openai.com/v1", model="gpt-4o-mini", api_key_env="OPENAI_API_KEY")


def _anthropic() -> ProviderCfg:  # the Anthropic Messages API over plain HTTPS (no extra library)
    return ProviderCfg(base_url="https://api.anthropic.com", model="claude-haiku-5-5", api_key_env="ANTHROPIC_API_KEY")


class ClaudeCliCfg(_Base):
    """The user's own Claude CLI (no API key). bridge_url is for an agent inside a container: scripts/claude_bridge.py on the host."""
    command: str = "claude"  # a name on PATH or a full path
    model: str = ""  # empty = the CLI's own default
    max_parallel: int = Field(2, ge=1, le=8)  # simultaneous `claude` processes
    daily_limit: int = Field(250, ge=0)  # Claude calls per day (per machine / data folder); 0 = unlimited
    agent_share: int = Field(60, ge=0, le=100)  # % of the daily limit the company-site AI agent may use; the rest is kept for matching/screening
    call_timeout_seconds: float = Field(120, ge=30)
    bridge_url: str = ""  # e.g. http://host.docker.internal:9324
    api_key_env: str = "CLAUDE_BRIDGE_TOKEN"  # the bridge's secret


class LLMCfg(_Base):
    provider: Literal["ollama", "groq", "gemini", "openai", "anthropic", "openai_compat", "claude_cli", "none"] = "ollama"
    fallback_chain: list[Literal["ollama", "groq", "gemini", "openai", "anthropic", "openai_compat", "claude_cli"]] = []
    timeout_seconds: float = 60
    retries: int = 2
    temperature: float = 0.1
    ollama: ProviderCfg = Field(default_factory=_ollama)
    groq: ProviderCfg = Field(default_factory=_groq)
    gemini: ProviderCfg = Field(default_factory=_gemini)
    openai: ProviderCfg = Field(default_factory=_openai)
    anthropic: ProviderCfg = Field(default_factory=_anthropic)
    openai_compat: ProviderCfg = Field(default_factory=_compat)
    claude_cli: ClaudeCliCfg = Field(default_factory=ClaudeCliCfg)


class AgentApplyCfg(_Base):
    """The AI agent for company / ATS sites (app/agent_apply, docs/AGENT_APPLY.md). It uses the configured LLM chain (incl. the Claude CLI and its
    daily limit). Which mode a user gets is `search.external_mode`; these are the safety caps that apply to every user."""
    enabled: bool = True  # False = rules only, whatever a user's external_mode says
    max_steps: int = Field(25, ge=3, le=60)  # observe -> act rounds for one job
    max_actions_per_step: int = Field(25, ge=1, le=50)  # the agent may send several actions (fill a whole page) in one reply
    max_llm_calls_per_job: int = Field(30, ge=1, le=200)
    daily_job_cap: int = Field(20, ge=0)  # jobs per user per day the agent may work on; 0 = unlimited
    step_timeout_seconds: int = Field(45, ge=5, le=300)  # one LLM call or one browser action
    vision: bool = False  # reserved: the current LLM providers are text-only, so screenshots are not sent (logged once if switched on)
    transcripts: bool = True  # keep a per-job step log under <user folder>/agent_apply/transcripts
    mail_wait_seconds: int = Field(120, ge=5, le=600)  # how long to wait for a verification email (code or link) from the user's mailbox
    extra_allowed_domains: list[str] = []  # besides the job's own site and the known ATS / sign-in / CDN domains


class QACfg(_Base):
    use_llm: bool = True
    min_confidence: float = Field(0.6, ge=0, le=1)
    # skip_job | use_default | pause_and_notify
    unanswerable_policy: Literal["skip_job", "use_default", "pause_and_notify"] = "skip_job"  # an unanswerable question skips that job: never answer with a made-up value
    # Used by use_default. Keys: text, number, textarea, yes_no (merged over built-in defaults; a question is never left blank).
    default_answers: dict[str, str] = {}
    share_contact_with_llm: bool = False  # send email/phone to the LLM? (off by default)
    wait_for_manual_seconds: int = 300  # headed mode only, for pause_and_notify
    ask_user: bool = True  # LinkedIn: a question that cannot be answered truthfully goes to the "Needs your input" inbox


# --------------------------------------------------------------------------- #
# Browser / safety / notify / api / storage
# --------------------------------------------------------------------------- #
class BrowserCfg(_Base):
    remote_url: str = ""  # ws://host:port/<secret> of a Playwright browser server on the user's computer (the backend runs in a container but the window shows on the desktop)
    headless: bool = False
    slow_mo_ms: int = 0
    user_agent: str = ""
    viewport_width: int = 1366
    viewport_height: int = 820
    locale: str = "en-IN"
    timezone_id: str = ""  # empty = same as schedule.timezone
    delay_min_seconds: float = 0.8
    delay_max_seconds: float = 2.8
    navigation_timeout_ms: int = 45000
    manual_challenge_wait_seconds: int = 300  # headed: how long to wait for you to solve CAPTCHA/OTP


class SafetyCfg(_Base):
    max_retries: int = 3
    backoff_base_seconds: float = 2.0
    breaker_failure_threshold: int = 5
    breaker_cooldown_hours: float = 6.0


class TelegramCfg(_Base):
    enabled: bool = False
    bot_token_env: str = "TELEGRAM_BOT_TOKEN"
    chat_id_env: str = "TELEGRAM_CHAT_ID"


class SlackCfg(_Base):
    enabled: bool = False
    webhook_url_env: str = "SLACK_WEBHOOK_URL"


class EmailCfg(_Base):
    enabled: bool = False
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    use_tls: bool = True
    username_env: str = "SMTP_USERNAME"
    password_env: str = "SMTP_PASSWORD"
    from_addr: str = ""
    to_addrs: list[str] = []


class NotifyCfg(_Base):
    events: list[str] = ["apply_summary", "challenge", "error", "qa_pause", "circuit_open", "ai_budget"]
    telegram: TelegramCfg = TelegramCfg()
    slack: SlackCfg = SlackCfg()
    email: EmailCfg = EmailCfg()


class ApiCfg(_Base):
    enabled: bool = False
    host: str = "127.0.0.1"
    port: int = 8080
    token_env: str = "API_TOKEN"


class StorageCfg(_Base):
    data_dir: str = "./data"  # sessions/<profile>/state.json live here
    db_path: str = ""  # default: <data_dir>/naukri_agent.db
    log_dir: str = ""  # default: <data_dir>/logs
    log_level: str = "INFO"
    log_max_mb: int = 5
    log_backups: int = 5


class RuntimeCfg(_Base):
    max_parallel_profiles: int = Field(6, ge=1, le=20)  # browsers open at the same time: one per running (user, site), so Naukri + LinkedIn of 3 users = 6 (RAM + rate-limit guard)


class OnboardingCfg(_Base):
    """CV drop-folder -> new user -> Naukri profile. See app/onboarding/."""
    inbox_dir: str = "config/resumes/inbox"
    processed_dir: str = "config/resumes/processed"
    poll_seconds: int = Field(30, ge=2)
    stable_seconds: int = Field(5, ge=1)  # a file must stop changing this long before it is processed
    search_locations: list[str] = []  # extra search cities for every new user; empty = the CV city (the user can edit it in the UI)
    use_llm: bool = True  # let the configured LLM refine roles/education (grounded in the CV text)
    naukri_login: bool = True  # after extraction, log in with the user's credentials
    populate_profile: bool = True  # fill EMPTY Naukri profile sections from the CV (never overwrites existing text)
    register_if_missing: bool = False  # try Naukri registration when login fails (OTP/CAPTCHA still need a human)
    spawn_agents: bool = True  # watch mode: start the always-on agent for each onboarded user


# --------------------------------------------------------------------------- #
# Profiles
# --------------------------------------------------------------------------- #
class ProfileCfg(_Base):
    name: str
    enabled: bool = True
    email: str = ""  # literal; if empty read env email_env
    email_env: str = ""  # default NAUKRI_EMAIL_<NAME>
    password_env: str = ""  # default NAUKRI_PASSWORD_<NAME>
    resume_path: str = ""
    profile_data_path: str = ""  # default config/profiles/<name>/profile_data.yaml
    skills_file: str = ""  # optional extra skills: one per line, "name" or "name: years"
    search: dict[str, Any] = {}  # per-profile overrides merged over the global `search`
    profile_update: dict[str, Any] = {}  # same for `profile_update`
    folder: str = ""  # per-user folder (config/profiles/<name>); may hold a .env with NAUKRI_EMAIL / NAUKRI_PASSWORD

    def _env_suffix(self) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "_", self.name).upper()


# --------------------------------------------------------------------------- #
# Profile data (single source of truth for answers + matching)
# --------------------------------------------------------------------------- #
class SkillExp(_Base):
    name: str
    years: float | None = None  # None = listed on the CV but the duration is unknown (never turned into 0 or a guess)


class Language(_Base):
    name: str
    level: str = ""  # free text as the user words it: Native, Fluent, Professional, Conversational, Basic ...


class Education(_Base):
    degree: str
    field: str = ""
    institution: str = ""
    year: int | None = None


# city -> (state, default pincode) used to fill address fields on company-site forms when the profile has none
CITY_INFO: dict[str, tuple[str, str]] = {
    "hyderabad": ("Telangana", "500081"), "secunderabad": ("Telangana", "500003"), "bengaluru": ("Karnataka", "560001"),
    "bangalore": ("Karnataka", "560001"), "chennai": ("Tamil Nadu", "600001"), "pune": ("Maharashtra", "411001"),
    "mumbai": ("Maharashtra", "400001"), "navi mumbai": ("Maharashtra", "400703"), "thane": ("Maharashtra", "400601"),
    "delhi": ("Delhi", "110001"), "new delhi": ("Delhi", "110001"), "gurgaon": ("Haryana", "122001"), "gurugram": ("Haryana", "122001"),
    "noida": ("Uttar Pradesh", "201301"), "kolkata": ("West Bengal", "700001"), "ahmedabad": ("Gujarat", "380001"),
    "kochi": ("Kerala", "682001"), "coimbatore": ("Tamil Nadu", "641001"), "jaipur": ("Rajasthan", "302001"),
    "indore": ("Madhya Pradesh", "452001"), "chandigarh": ("Chandigarh", "160017"), "vijayawada": ("Andhra Pradesh", "520001"),
    "visakhapatnam": ("Andhra Pradesh", "530001"), "thiruvananthapuram": ("Kerala", "695001"), "nagpur": ("Maharashtra", "440001"),
    "mysuru": ("Karnataka", "570001"), "mysore": ("Karnataka", "570001"), "bhubaneswar": ("Odisha", "751001"),
}


class CustomAnswer(_Base):
    match: str  # regex matched (case-insensitive) against the question
    answer: str


class ProfileData(_Base):
    name: str
    email: str = ""
    phone: str = ""
    total_experience_years: float
    # Personal facts a CV cannot contain (CTC, notice period) are NEVER invented: unset = None. A screening question that
    # needs one of them is then not answered, and the job is skipped rather than answered with a made-up number.
    current_ctc_lpa: float | None = None
    expected_ctc_lpa: float | None = None
    notice_period_days: int | None = None  # 0 = immediate joiner
    serving_notice: bool = False
    location: str = ""  # current city (from the CV or the user's preferences)
    preferred_locations: list[str] = []
    target_roles: list[str] = []  # job titles the user is aiming for (from the CV / preferences); used to judge relevance
    notes: str = ""  # free-text preferences ("remote only", "no night shifts", "startups preferred" ...) shown to the LLM
    skills: list[SkillExp] = []
    education: list[Education] = []
    current_company: str = ""
    current_role: str = ""
    willing_to_relocate: bool = False  # answered only from what the user says; relocation questions name specific cities
    # (legacy, now ignored: CTC questions are always answered) True = answer CTC questions with the values above even if they are 0 (explicit owner choice).
    answer_ctc_even_if_zero: bool = False
    links: dict[str, str] = {}  # e.g. linkedin / github / portfolio, used on company-site forms
    # Company-site forms ask for these. All optional: sensible defaults are derived (city from `location`, state/pincode from the city).
    address_line: str = ""
    city: str = ""
    state: str = ""
    pincode: str = ""
    country: str = "India"
    nationality: str = ""  # never assumed: an empty value leaves the question unanswered
    gender: str = ""  # empty = choose "prefer not to say" where offered
    pan_number: str = ""  # optional; only ever typed where a form asks for it, never guessed (empty = such questions go to "Needs your input")
    date_of_birth: str = ""  # YYYY-MM-DD. Never invented: forms that require it stop for review when this is empty
    work_authorized: bool = True  # authorised to work in `country` (India by default: Naukri's market)
    authorized_countries: list[str] = []  # other countries the user may legally work in without sponsorship (LinkedIn jobs abroad)
    requires_sponsorship: bool | None = None  # None = not stated: a sponsorship question for a country the user is not authorised in is ASKED, not guessed
    languages: list[Language] = []  # e.g. [{name: English, level: Professional}]
    expected_salary: dict[str, float] = {}  # annual amounts in other currencies, e.g. {USD: 90000}; INR comes from expected_ctc_lpa
    security_clearance: bool | None = None  # None = not stated
    current_job_description: str = ""  # text for the current-job 'Job profile' (loaded from current_job_description.txt if present)
    custom_answers: list[CustomAnswer] = []

    @field_validator("skills", mode="before")
    @classmethod
    def _skills(cls, v: Any) -> Any:
        return [{"name": s} if isinstance(s, str) else s for s in (v or [])]

    def skill_years(self, name: str) -> float | None:
        n = name.strip().lower()
        for s in self.skills:
            if s.name.strip().lower() == n:
                return s.years
        return None

    def resolved_city(self) -> str:
        return self.city or self.location

    def resolved_state(self) -> str:
        return self.state or CITY_INFO.get(self.resolved_city().lower(), ("", ""))[0]

    def resolved_pincode(self) -> str:
        return self.pincode or CITY_INFO.get(self.resolved_city().lower(), ("", ""))[1]

    def resolved_address(self) -> str:
        return self.address_line or ", ".join(x for x in (self.resolved_city(), self.resolved_state(), self.resolved_pincode()) if x)

    def passout_year(self) -> int:
        """Graduation year from education, else derived from total experience (documented default, not a claim from the CV)."""
        from datetime import date
        for e in self.education:
            if e.year:
                return int(e.year)
        return date.today().year - int(self.total_experience_years + 0.999)

    @model_validator(mode="after")
    def _clean(self) -> "ProfileData":
        # 0 / negative CTC means "not provided" (a stored 0 is a leftover placeholder, not a salary)
        if self.current_ctc_lpa is not None and self.current_ctc_lpa <= 0:
            self.current_ctc_lpa = None
        if self.expected_ctc_lpa is not None and self.expected_ctc_lpa <= 0:
            self.expected_ctc_lpa = None
        return self

    def missing_fields(self) -> list[str]:
        """Facts the user has not provided; screening questions that need them cannot be answered truthfully."""
        keys = ("current_ctc_lpa", "expected_ctc_lpa", "notice_period_days")
        return [k for k in keys if getattr(self, k) is None]

    def llm_context(self, include_contact: bool = False) -> dict[str, Any]:
        d = self.model_dump(exclude={"custom_answers"})
        if not include_contact:
            d.pop("email", None)
            d.pop("phone", None)
        return d


# --------------------------------------------------------------------------- #
# Root settings
# --------------------------------------------------------------------------- #
class Settings(_Base):
    app_env: Literal["local", "cloud"] = "local"
    active_profile: str = ""
    context_file: str = "CONTEXT.md"  # standing requirements read at startup (brief is fed to the LLM)
    context_max_chars: int = Field(2500, ge=200)
    profiles_dir: str = "config/profiles"  # every sub-folder here is a user (folder name = user name)
    profiles: list[ProfileCfg] = []
    onboarding: OnboardingCfg = OnboardingCfg()
    runtime: RuntimeCfg = RuntimeCfg()
    schedule: ScheduleCfg = ScheduleCfg()
    search: SearchCfg = SearchCfg()
    profile_update: ProfileUpdateCfg = ProfileUpdateCfg()
    llm: LLMCfg = LLMCfg()
    qa: QACfg = QACfg()
    agent_apply: AgentApplyCfg = AgentApplyCfg()
    browser: BrowserCfg = BrowserCfg()
    safety: SafetyCfg = SafetyCfg()
    notify: NotifyCfg = NotifyCfg()
    api: ApiCfg = ApiCfg()
    storage: StorageCfg = StorageCfg()
    config_path: str = Field(default="", exclude=True)

    @model_validator(mode="after")
    def _post(self) -> "Settings":
        if self.app_env == "cloud" and os.environ.get("VNC") != "1" and not self.browser.remote_url:
            self.browser.headless = True  # no display in the cloud (unless the container runs a virtual screen: VNC=1)
        if not self.schedule.timezone:
            self.schedule.timezone = detect_timezone()
        if not self.browser.timezone_id:
            self.browser.timezone_id = self.schedule.timezone
        data_dir = Path(self.storage.data_dir)
        if not self.storage.db_path:
            self.storage.db_path = str(data_dir / "naukri_agent.db")
        if not self.storage.log_dir:
            self.storage.log_dir = str(data_dir / "logs")
        names = [p.name for p in self.profiles]
        if len(set(names)) != len(names):
            raise ValueError("duplicate profile names")
        if self.profiles and not self.active_profile:
            self.active_profile = names[0]
        if self.active_profile and names and self.active_profile not in names:
            raise ValueError(f"active_profile '{self.active_profile}' not in profiles {names}")
        return self

    # ---- profile helpers -------------------------------------------------- #
    def get_profile(self, name: str) -> ProfileCfg:
        for p in self.profiles:
            if p.name == name:
                return p
        raise ConfigError(f"unknown profile '{name}'; known: {[p.name for p in self.profiles]}")

    def profiles_to_run(self, cli_names: list[str] | None = None) -> list[ProfileCfg]:
        """CLI names (comma lists and 'all' allowed) -> profiles, else the active profile."""
        flat = [n.strip() for item in (cli_names or []) for n in item.split(",") if n.strip()]
        if "all" in flat:
            return [p for p in self.profiles if p.enabled]
        if flat:
            return [self.get_profile(n) for n in flat]
        if self.active_profile:
            return [self.get_profile(self.active_profile)]
        first = next((p for p in self.profiles if p.enabled), None)
        if first is None:
            raise ConfigError("no users yet: add one in the web UI (upload a CV) or put a CV in config/resumes/inbox")
        return [first]

    def credentials(self, profile: ProfileCfg) -> tuple[str, str]:
        sfx = profile._env_suffix()
        local: dict[str, str | None] = {}
        if profile.folder and (Path(profile.folder) / ".env").is_file():
            local = dotenv_values(Path(profile.folder) / ".env")
        # the user's own folder (entered in the UI) wins; per-user env vars are only a fallback (CI / containers). Never a shared login.
        pw_env = profile.password_env or f"NAUKRI_PASSWORD_{sfx}"
        email = profile.email or local.get("NAUKRI_EMAIL") or os.environ.get(profile.email_env or f"NAUKRI_EMAIL_{sfx}", "") or ""
        password = local.get("NAUKRI_PASSWORD") or os.environ.get(pw_env, "") or ""
        if not email or not password:
            raise ConfigError(f"missing credentials for profile '{profile.name}': set {pw_env} in .env, or NAUKRI_EMAIL / NAUKRI_PASSWORD in {profile.folder or 'its folder'}/.env")
        return email, password

    def linkedin_credentials(self, profile: ProfileCfg) -> tuple[str, str]:
        """LINKEDIN_EMAIL / LINKEDIN_PASSWORD from the user's own .env (or env vars LINKEDIN_EMAIL_<NAME> / LINKEDIN_PASSWORD_<NAME>)."""
        sfx = profile._env_suffix()
        local: dict[str, str | None] = {}
        if profile.folder and (Path(profile.folder) / ".env").is_file():
            local = dotenv_values(Path(profile.folder) / ".env")
        email = local.get("LINKEDIN_EMAIL") or os.environ.get(f"LINKEDIN_EMAIL_{sfx}", "") or ""
        password = local.get("LINKEDIN_PASSWORD") or os.environ.get(f"LINKEDIN_PASSWORD_{sfx}", "") or ""
        if not email or not password:
            raise ConfigError(f"missing LinkedIn login for '{profile.name}': add it in the UI (Edit user, LinkedIn) or set LINKEDIN_EMAIL / LINKEDIN_PASSWORD in {profile.folder or 'its folder'}/.env")
        return email, password

    def linkedin_session_path(self, profile: ProfileCfg) -> Path:
        return self.session_dir(profile) / "linkedin_state.json"

    def effective_search(self, profile: ProfileCfg) -> SearchCfg:
        merged = deep_merge(self.search.model_dump(), profile.search)
        return SearchCfg(**merged)

    def live(self, profile: ProfileCfg, data: ProfileData | None = None) -> tuple[ProfileCfg, ProfileData, SearchCfg]:
        """The user's CURRENT saved preferences (CTC, notice period, excluded companies, limits ...). Long runs call this before every job, so a
        change saved in the web UI applies to the very next job without restarting. If the files are mid-write or invalid, the previous values stay."""
        cur = next((p for p in self.profiles if p.name == profile.name), profile)
        try:
            fresh = self.load_profile_data(cur)
        except Exception:  # noqa: BLE001 - keep working with what we had
            fresh = data
        if fresh is None:
            fresh = self.load_profile_data(cur)
        try:
            cfg = self.effective_search(cur)
        except Exception:  # noqa: BLE001
            cfg = self.effective_search(profile)
        if data is not None:
            changed = sorted(k for k, v in fresh.model_dump().items() if v != data.model_dump().get(k))
            if changed:
                logging.getLogger(__name__).info("preferences reloaded", extra={"ctx": {"profile": cur.name, "changed": changed}})
        return cur, fresh, cfg

    def effective_update(self, profile: ProfileCfg) -> ProfileUpdateCfg:
        return ProfileUpdateCfg(**deep_merge(self.profile_update.model_dump(), profile.profile_update))

    def profile_data_path(self, profile: ProfileCfg) -> Path:
        return Path(profile.profile_data_path or f"config/profiles/{profile.name}/profile_data.yaml")

    def session_dir(self, profile: ProfileCfg) -> Path:
        return Path(self.storage.data_dir) / "sessions" / re.sub(r"[^A-Za-z0-9_-]", "_", profile.name)

    def load_profile_data(self, profile: ProfileCfg) -> ProfileData:
        path = self.profile_data_path(profile)
        if not path.exists():
            raise ConfigError(f"profile data file not found: {path}")
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        data = ProfileData(**raw)
        jd = path.parent / "current_job_description.txt"
        if not data.current_job_description and jd.exists():
            data.current_job_description = jd.read_text(encoding="utf-8").strip()
        if profile.skills_file and Path(profile.skills_file).exists():
            known = {s.name.lower() for s in data.skills}
            for line in Path(profile.skills_file).read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                name, _, yrs = line.partition(":")
                if name.strip().lower() not in known:
                    data.skills.append(SkillExp(name=name.strip(), years=float(yrs) if yrs.strip() else 0))
        return data


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def deep_merge(base: dict[str, Any], over: Mapping[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


_SHORTCUTS = {
    "APP_ENV": ("app_env",),
    "ACTIVE_PROFILE": ("active_profile",),
    "LLM_PROVIDER": ("llm", "provider"),
    "HEADLESS": ("browser", "headless"),
    "CLAUDE_DAILY_LIMIT": ("llm", "claude_cli", "daily_limit"),
}


def _set_path(data: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    cur = data
    for p in path[:-1]:
        if not isinstance(cur.get(p), dict):
            cur[p] = {}
        cur = cur[p]
    cur[path[-1]] = value


def _parse(v: str) -> Any:
    try:
        return yaml.safe_load(v)
    except yaml.YAMLError:
        return v


def apply_env_overrides(data: dict[str, Any], env: Mapping[str, str]) -> dict[str, Any]:
    for key, raw in env.items():
        if key.startswith("NA_"):
            path = tuple(p for p in key[3:].lower().split("__") if p)
            if path and raw != "":
                _set_path(data, path, _parse(raw))
    for key, path in _SHORTCUTS.items():
        if env.get(key, "") != "":
            _set_path(data, path, _parse(env[key]))
    return data


_RESUME_EXTS = (".pdf", ".docx", ".doc")


def discover_profiles(root: Path, explicit: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Folder-per-user: every sub-folder of `root` with a profile_data.yaml (or a resume) is a profile named after the folder.

    Folder layout (all optional except profile_data.yaml):
        <root>/<user>/profile_data.yaml      answers + matching data
        <root>/<user>/<anything>.pdf|docx    the resume (first match; `resume.*` preferred)
        <root>/<user>/overrides.yaml         per-user `search:` / `profile_update:` / `enabled:` / `skills_file:` ...
        <root>/<user>/.env                   NAUKRI_EMAIL=... NAUKRI_PASSWORD=...
    Entries in config.yaml `profiles:` with the same name win field-by-field over what is discovered.
    Folders starting with '.' or '_' are ignored (use `_template`).
    """
    by_name = {p["name"]: dict(p) for p in explicit if isinstance(p, dict) and "name" in p}
    order = [p["name"] for p in explicit if isinstance(p, dict) and "name" in p]
    if root.is_dir():
        for d in sorted(root.iterdir(), key=lambda x: x.name.lower()):
            if not d.is_dir() or d.name[0] in "._":
                continue
            resumes = sorted((f for f in d.iterdir() if f.suffix.lower() in _RESUME_EXTS and not f.name.startswith(".")),
                             key=lambda f: (f.stem.lower() != "resume", f.name.lower()))
            if not (d / "profile_data.yaml").exists() and not resumes:
                continue
            found: dict[str, Any] = {"name": d.name, "folder": str(d)}
            if (d / "profile_data.yaml").exists():
                found["profile_data_path"] = str(d / "profile_data.yaml")
            if resumes:
                found["resume_path"] = str(resumes[0])
            ov = d / "overrides.yaml"
            if ov.exists():
                found = deep_merge(found, yaml.safe_load(ov.read_text(encoding="utf-8")) or {})
            found["name"] = d.name
            if d.name in by_name:
                merged = deep_merge(found, {k: v for k, v in by_name[d.name].items() if v not in ("", None)})
                by_name[d.name] = merged
            else:
                by_name[d.name] = found
                order.append(d.name)
    for n, p in by_name.items():  # explicit-only profiles still get their default folder (for the credentials .env)
        if not p.get("folder") and (root / n).is_dir():
            p["folder"] = str(root / n)
    return [by_name[n] for n in order]


def load_settings(path: str | os.PathLike[str] | None = None, env: Mapping[str, str] | None = None,
                  app_settings: bool | None = None) -> Settings:
    """Settings = built-in neutral defaults  <  optional config file (advanced / deployment)  <  env vars  <  what the user saved in the UI.

    No config file is needed: a fresh install starts with no users and no settings. People, preferences and logins live in
    config/profiles/<user>/; machine settings (AI model, browser, time zone) are edited on the Settings page and stored in
    <data_dir>/app_settings.json.
    """
    load_dotenv(override=False)  # real env vars win over .env
    env = env if env is not None else os.environ
    if env is os.environ:  # share/.env fills the AI options (LLM_PROVIDER, CLAUDE_DAILY_LIMIT, API keys) that are not already set
        from app.user_env import load_shared_into_environ
        load_shared_into_environ()
    chosen = str(path or "")
    if not chosen and env.get("CONFIG_FILE") and Path(str(env["CONFIG_FILE"])).is_file():
        chosen = str(env["CONFIG_FILE"])
    if not chosen and Path("config/config.yaml").is_file():  # note: Path("") == Path("."), so decide before building a Path
        chosen = "config/config.yaml"
    cfg_path = Path(chosen) if chosen else Path("config/config.yaml")
    if chosen and not cfg_path.is_file():
        raise ConfigError(f"config file not found: {cfg_path}")
    raw = (yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}) if chosen else {}
    envs = raw.pop("environments", {}) or {}
    app_env = str(env.get("APP_ENV") or raw.get("app_env") or "local")
    raw = deep_merge(raw, envs.get(app_env, {}) or {})
    raw["app_env"] = app_env
    raw = apply_env_overrides(raw, env)
    if app_settings if app_settings is not None else path is None:
        from app import app_settings as ui_settings

        data_dir = str((raw.get("storage") or {}).get("data_dir") or "./data")
        raw = deep_merge(raw, ui_settings.load(data_dir))
        ui_settings.export_secrets(data_dir)
    raw["profiles"] = discover_profiles(Path(str(raw.get("profiles_dir") or "config/profiles")), raw.get("profiles") or [])
    try:
        s = Settings(**raw)
    except Exception as e:  # pydantic ValidationError -> friendly
        raise ConfigError(f"invalid config {cfg_path}: {e}") from e
    s.config_path = str(cfg_path) if chosen else ""
    return s
