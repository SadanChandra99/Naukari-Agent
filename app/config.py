"""Configuration loading.

Precedence (lowest -> highest):
  1. config.yaml (base)
  2. config.yaml -> environments.<APP_ENV> overlay (local | cloud)
  3. environment variables  NA_<SECTION>__<KEY>=value  (value parsed as YAML)
  4. shortcut env vars (APP_ENV, ACTIVE_PROFILE, LLM_PROVIDER, DRY_RUN, HEADLESS)

Secrets (passwords, API keys, tokens) are never stored in YAML: the YAML only
names the environment variable to read them from.
"""
from __future__ import annotations

import contextvars
import copy
import os
import re
from pathlib import Path
from typing import Any, Literal, Mapping

import yaml
from dotenv import dotenv_values, load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.errors import ConfigError


# Per-run override set by the web API's run manager: True = force dry-run, False = live (still subject to approval).
RUN_DRY_RUN: contextvars.ContextVar[bool | None] = contextvars.ContextVar("run_dry_run", default=None)


class _Base(BaseModel):
    # extra="forbid" turns typos in config.yaml into loud errors.
    model_config = ConfigDict(extra="forbid")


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
    timezone: str = "Asia/Kolkata"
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
    update_summary: bool = False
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
    exclude_keywords: list[str] = ["intern", "unpaid", "trainee"]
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
    external_exclude_companies: list[str] = ["Accenture"]  # never apply on these companies' own sites
    use_early_access: bool = True  # also scan Naukri's 'Early access roles' and share interest in matching ones
    delay_between_applications_seconds: list[int] = [20, 60]
    dry_run: bool = True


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
    return ProviderCfg(base_url="https://generativelanguage.googleapis.com", model="gemini-2.5-flash",
                       api_key_env="GEMINI_API_KEY")


def _compat() -> ProviderCfg:
    return ProviderCfg(base_url="http://localhost:1234/v1", model="local-model",
                       api_key_env="OPENAI_COMPAT_API_KEY")


class LLMCfg(_Base):
    provider: Literal["ollama", "groq", "gemini", "openai_compat", "none"] = "ollama"
    fallback_chain: list[Literal["ollama", "groq", "gemini", "openai_compat"]] = []
    timeout_seconds: float = 60
    retries: int = 2
    temperature: float = 0.1
    ollama: ProviderCfg = Field(default_factory=_ollama)
    groq: ProviderCfg = Field(default_factory=_groq)
    gemini: ProviderCfg = Field(default_factory=_gemini)
    openai_compat: ProviderCfg = Field(default_factory=_compat)


class QACfg(_Base):
    use_llm: bool = True
    min_confidence: float = Field(0.6, ge=0, le=1)
    # skip_job | use_default | pause_and_notify
    unanswerable_policy: Literal["skip_job", "use_default", "pause_and_notify"] = "use_default"  # never skip a job over a question
    # Used by use_default. Keys: text, number, textarea, yes_no (merged over built-in defaults; a question is never left blank).
    default_answers: dict[str, str] = {}
    share_contact_with_llm: bool = False  # send email/phone to the LLM? (off by default)
    wait_for_manual_seconds: int = 300  # headed mode only, for pause_and_notify


# --------------------------------------------------------------------------- #
# Browser / safety / notify / api / storage
# --------------------------------------------------------------------------- #
class BrowserCfg(_Base):
    headless: bool = False
    slow_mo_ms: int = 0
    user_agent: str = ""
    viewport_width: int = 1366
    viewport_height: int = 820
    locale: str = "en-IN"
    timezone_id: str = "Asia/Kolkata"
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
    events: list[str] = ["apply_summary", "challenge", "error", "qa_pause", "circuit_open"]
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
    max_parallel_profiles: int = Field(3, ge=1, le=20)  # browsers running at the same time (RAM + Naukri rate-limit guard)


class OnboardingCfg(_Base):
    """CV drop-folder -> new user -> Naukri profile. See app/onboarding/."""
    inbox_dir: str = "config/resumes/inbox"
    processed_dir: str = "config/resumes/processed"
    poll_seconds: int = Field(30, ge=2)
    stable_seconds: int = Field(5, ge=1)  # a file must stop changing this long before it is processed
    auto_approve: bool = False  # new users start applying live right away (default: dry-run until approved: true)
    search_locations: list[str] = ["Hyderabad", "Bengaluru", "Pune", "Chennai"]  # first = primary; written to the user's overrides.yaml
    use_llm: bool = True  # let the configured LLM refine roles/education (grounded in the CV text)
    naukri_login: bool = True  # after extraction, log in with the user's credentials
    populate_profile: bool = True  # fill EMPTY Naukri profile sections from the CV (never overwrites existing text)
    register_if_missing: bool = False  # try Naukri registration when login fails (OTP/CAPTCHA still need a human)
    spawn_agents: bool = True  # watch mode: start the always-on agent for each onboarded user (dry-run until approved)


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
    approved: bool = True  # onboarded users start False: applications stay dry-run until the owner sets `approved: true`
    folder: str = ""  # per-user folder (config/profiles/<name>); may hold a .env with NAUKRI_EMAIL / NAUKRI_PASSWORD

    def _env_suffix(self) -> str:
        return re.sub(r"[^A-Za-z0-9]+", "_", self.name).upper()


# --------------------------------------------------------------------------- #
# Profile data (single source of truth for answers + matching)
# --------------------------------------------------------------------------- #
class SkillExp(_Base):
    name: str
    years: float = 0


class Education(_Base):
    degree: str
    field: str = ""
    institution: str = ""
    year: int | None = None


DEFAULT_CTC_LPA = 15.0


class CustomAnswer(_Base):
    match: str  # regex matched (case-insensitive) against the question
    answer: str


class ProfileData(_Base):
    name: str
    email: str = ""
    phone: str = ""
    total_experience_years: float
    # Defaults (when a profile does not say otherwise): current CTC 15 LPA, expected = current, immediate joiner,
    # open to relocation, based in / searching Hyderabad. Override per profile in profile_data.yaml.
    current_ctc_lpa: float = DEFAULT_CTC_LPA
    expected_ctc_lpa: float = 0  # 0/unset -> same as current CTC
    notice_period_days: int | None = 0  # 0 = immediate joiner (null/unset is treated the same)
    serving_notice: bool = False
    location: str = "Hyderabad"
    preferred_locations: list[str] = []
    skills: list[SkillExp] = []
    education: list[Education] = []
    current_company: str = ""
    current_role: str = ""
    willing_to_relocate: bool = True
    # (legacy, now ignored: CTC questions are always answered) True = answer CTC questions with the values above even if they are 0 (explicit owner choice).
    answer_ctc_even_if_zero: bool = False
    links: dict[str, str] = {}  # e.g. linkedin / github / portfolio, used on company-site forms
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

    @model_validator(mode="after")
    def _defaults(self) -> "ProfileData":
        if not self.current_ctc_lpa or self.current_ctc_lpa < 0:
            self.current_ctc_lpa = DEFAULT_CTC_LPA
        if not self.expected_ctc_lpa or self.expected_ctc_lpa < 0:
            self.expected_ctc_lpa = self.current_ctc_lpa
        if self.notice_period_days is None:
            self.notice_period_days = 0
        return self

    def defaulted_fields(self) -> list[str]:
        """Owner-only facts the profile did not set explicitly (a default is being used)."""
        keys = ("current_ctc_lpa", "expected_ctc_lpa", "notice_period_days", "willing_to_relocate")
        return [k for k in keys if k not in self.model_fields_set]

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
    browser: BrowserCfg = BrowserCfg()
    safety: SafetyCfg = SafetyCfg()
    notify: NotifyCfg = NotifyCfg()
    api: ApiCfg = ApiCfg()
    storage: StorageCfg = StorageCfg()
    config_path: str = Field(default="", exclude=True)

    @model_validator(mode="after")
    def _post(self) -> "Settings":
        if self.app_env == "cloud" and os.environ.get("VNC") != "1":
            self.browser.headless = True  # no display in the cloud (unless the container runs a virtual screen: VNC=1)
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
        return [self.get_profile(self.active_profile)]

    def credentials(self, profile: ProfileCfg) -> tuple[str, str]:
        sfx = profile._env_suffix()
        local: dict[str, str | None] = {}
        if profile.folder and (Path(profile.folder) / ".env").is_file():
            local = dotenv_values(Path(profile.folder) / ".env")
        email = profile.email or os.environ.get(profile.email_env or f"NAUKRI_EMAIL_{sfx}", "") or local.get("NAUKRI_EMAIL") or ""
        pw_env = profile.password_env or f"NAUKRI_PASSWORD_{sfx}"
        password = os.environ.get(pw_env, "") or local.get("NAUKRI_PASSWORD") or ""
        if not email or not password:
            raise ConfigError(f"missing credentials for profile '{profile.name}': set {pw_env} in .env, or NAUKRI_EMAIL / NAUKRI_PASSWORD in {profile.folder or 'its folder'}/.env")
        return email, password

    def effective_search(self, profile: ProfileCfg) -> SearchCfg:
        merged = deep_merge(self.search.model_dump(), profile.search)
        override = RUN_DRY_RUN.get()
        if override is not None:
            merged["dry_run"] = override
        if not self.apply_allowed(profile):
            merged["dry_run"] = True  # the approval gate always wins
        return SearchCfg(**merged)

    def apply_allowed(self, profile: ProfileCfg) -> bool:
        """Approval gate: unapproved profiles, or profile data that still has TODO(user) placeholders, never submit."""
        approved = profile.approved
        ov = Path(profile.folder) / "overrides.yaml" if profile.folder else None
        if ov and ov.is_file():  # re-read live so approving a user needs no restart
            approved = bool((yaml.safe_load(ov.read_text(encoding="utf-8")) or {}).get("approved", approved))
        if not approved:
            return False
        path = self.profile_data_path(profile)
        return not (path.exists() and "TODO(user)" in path.read_text(encoding="utf-8"))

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
    "DRY_RUN": ("search", "dry_run"),
    "HEADLESS": ("browser", "headless"),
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


def load_settings(path: str | os.PathLike[str] | None = None, env: Mapping[str, str] | None = None) -> Settings:
    load_dotenv(override=False)  # real env vars win over .env
    env = env if env is not None else os.environ
    chosen = str(path or env.get("CONFIG_FILE") or "")
    if not chosen:  # note: Path("") == Path("."), so decide before building a Path
        chosen = next((c for c in ("config/config.yaml", "config/config.example.yaml") if Path(c).exists()), "")
    cfg_path = Path(chosen) if chosen else Path("config/config.yaml")
    if not chosen or not cfg_path.is_file():
        raise ConfigError(f"config file not found: {cfg_path} (copy config/config.example.yaml to config/config.yaml)")
    raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    envs = raw.pop("environments", {}) or {}
    app_env = str(env.get("APP_ENV") or raw.get("app_env") or "local")
    raw = deep_merge(raw, envs.get(app_env, {}) or {})
    raw["app_env"] = app_env
    raw = apply_env_overrides(raw, env)
    raw["profiles"] = discover_profiles(Path(str(raw.get("profiles_dir") or "config/profiles")), raw.get("profiles") or [])
    try:
        s = Settings(**raw)
    except Exception as e:  # pydantic ValidationError -> friendly
        raise ConfigError(f"invalid config {cfg_path}: {e}") from e
    s.config_path = str(cfg_path)
    return s
