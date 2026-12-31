"""Read / write one user's editable parameters (the single place the API, CLI scripts and UI all go through).

Storage (per user, in config/profiles/<name>/):
  profile_data.yaml  - facts the agent answers with: CTC, notice period, relocation, locations ... (comments preserved)
  overrides.yaml     - how it searches / whether it may apply live: `search:` overrides, `enabled:`
  .env               - NAUKRI_EMAIL / NAUKRI_PASSWORD (write-only through the API; chmod 600)

`ProfileParams` is both the validation model and the source of the form schema the frontend renders.
"""
from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import ProfileData, ProfileUpdateCfg, SearchCfg
from app.errors import ConfigError

NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


def safe_name(name: str) -> str:
    """Folder-safe user name; rejects anything that could escape the profiles directory."""
    n = re.sub(r"[^A-Za-z0-9]+", "_", name.strip()).strip("_")
    if not NAME_RX.match(n):
        raise ConfigError(f"invalid profile name '{name}' (use letters, numbers, - and _)")
    return n


def F(default: Any, label: str, group: str, target: str, help: str = "", **kw: Any) -> Any:  # noqa: N802
    return Field(None, title=label, description=help, json_schema_extra={"group": group, "target": target, "default": default}, **kw)


class ProfileParams(BaseModel):
    """Everything a beginner can set from the UI. Unset (None) = use the default shown next to the field."""
    model_config = ConfigDict(extra="forbid")

    # --- about you (answers to recruiter questions) ---
    current_ctc_lpa: float | None = F(None, "Current CTC (LPA)", "Your details", "profile", "Annual salary in lakhs. Never guessed: if empty, jobs that ask for it are skipped.", ge=0, le=500)
    expected_ctc_lpa: float | None = F(None, "Expected CTC (LPA)", "Your details", "profile", "Never guessed: if empty, jobs that ask for it are skipped.", ge=0, le=500)
    notice_period_days: int | None = F(None, "Notice period (days)", "Your details", "profile", "0 = immediate joiner. Never guessed: if empty, jobs that ask for it are skipped.", ge=0, le=180)
    serving_notice: bool | None = F(False, "Currently serving notice", "Your details", "profile")
    willing_to_relocate: bool | None = F(False, "Willing to relocate", "Your details", "profile")
    location: str | None = F("", "Current city", "Your details", "profile", max_length=60)
    preferred_locations: list[str] | None = F([], "Preferred locations (first = primary)", "Where to apply", "profile", max_length=10)
    address_line: str | None = F("", "Address (company-site forms)", "Company-site applications", "profile", "Leave empty to use your city, state and pincode.", max_length=200)
    city: str | None = F("same as current city", "City", "Company-site applications", "profile", max_length=60)
    state: str | None = F("from the city", "State", "Company-site applications", "profile", max_length=60)
    pincode: str | None = F("from the city", "Pincode", "Company-site applications", "profile", "6 digits.", pattern=r"^\d{6}$")
    gender: str | None = F("prefer not to say", "Gender (only if a form needs it)", "Company-site applications", "profile", max_length=30)
    date_of_birth: str | None = F("never invented", "Date of birth (YYYY-MM-DD)", "Company-site applications", "profile", "Needed only by forms that require it; those forms stop for review if empty.", max_length=10)
    external_create_accounts: bool | None = F(True, "Create / use accounts on company sites", "Company-site applications", "search", "Needed by sites that make you register before applying. The password is generated and kept on this computer.")
    external_mode: str | None = F("hybrid", "How company-site forms are filled", "Company-site applications", "search", "Type one of: hybrid (built-in filler first, the AI agent only when it gets stuck), agent (the AI agent first), rules (built-in filler only, no AI). The AI agent uses your configured AI model.", pattern=r"^(rules|agent|hybrid)$")
    # --- search ---
    keywords: list[str] | None = F([], "Job titles / keywords", "What to apply for", "search", "The job titles to search for, e.g. the role you want next. Taken from your CV; edit freely.", max_length=15)
    locations: list[str] | None = F([], "Search locations (first = primary)", "Where to apply", "search", max_length=10)
    experience_min: float | None = F(0, "Min experience (years)", "What to apply for", "search", ge=0, le=40)
    experience_max: float | None = F(40, "Max experience (years)", "What to apply for", "search", ge=0, le=40)
    salary_min_lpa: float | None = F(None, "Minimum salary (LPA)", "What to apply for", "search", "Skip jobs that state a lower salary.", ge=0, le=500)
    min_match_score: int | None = F(70, "Minimum match score (0-100)", "What to apply for", "search", "Higher = fewer, better-matching jobs.", ge=0, le=100)
    company_whitelist: list[str] | None = F([], "Companies to apply to", "What to apply for", "search", "Jobs at these companies get a score bonus. Turn on the switch below to apply ONLY to them.", max_length=100)
    whitelist_only: bool | None = F(False, "Apply ONLY to the companies above", "What to apply for", "search", "Off = they are just preferred. On = every other company is skipped (needs at least one company in the list).")
    notes: str | None = F("", "Anything else the agent should know", "What to apply for", "profile", "Free text, e.g. 'remote only', 'no night shifts', 'startups preferred'. Used to judge job fit; never used to invent facts about you.", max_length=600)
    exclude_keywords: list[str] | None = F([], "Words to avoid in titles", "What to apply for", "search", max_length=30)
    company_blacklist: list[str] | None = F([], "Never apply to these companies", "What to apply for", "search", max_length=100)
    apply_on_company_site: bool | None = F(True, "Also apply on company websites", "Limits", "search")
    max_applications_per_day: int | None = F(0, "Max applications per day (0 = no limit)", "Limits", "search", ge=0, le=1000)
    max_applications_per_run: int | None = F(0, "Max applications per run (0 = no limit)", "Limits", "search", ge=0, le=1000)
    # --- LinkedIn (read-only on the profile: it only searches and applies) ---
    li_enabled: bool | None = F(False, "Apply on LinkedIn too", "LinkedIn", "search", "Needs the LinkedIn login (Edit user). The agent never edits your LinkedIn profile.")
    li_keywords: list[str] | None = F([], "LinkedIn job titles", "LinkedIn", "search", "Empty = the job titles above.", max_length=15)
    li_locations: list[str] | None = F([], "LinkedIn locations", "LinkedIn", "search", "Empty = the search locations above. Add 'Remote' style countries/cities as LinkedIn writes them.", max_length=10)
    li_work_modes: list[str] | None = F([], "Work modes", "LinkedIn", "search", "Any of: remote, hybrid, on-site. Empty = any.", max_length=3)
    li_experience_levels: list[str] | None = F([], "Seniority levels", "LinkedIn", "search", "Any of: internship, entry, associate, mid-senior, director, executive. Empty = chosen from your years of experience.", max_length=6)
    li_easy_apply: bool | None = F(True, "Use LinkedIn Easy Apply", "LinkedIn", "search")
    li_external_apply: bool | None = F(True, "Also apply on company websites", "LinkedIn", "search", "Follows LinkedIn's Apply button to the employer / ATS site and fills the form from your data. Asks you when something is missing.")
    li_create_accounts: bool | None = F(False, "Create accounts on company sites when needed", "LinkedIn", "search", "Off = jobs whose site demands an account are left for you ('Finish manually'). On = the agent registers with your email and a generated password kept on this computer.")
    li_skip_sites: list[str] | None = F([], "Never apply on these sites", "LinkedIn", "search", "Company site or ATS names, e.g. workday, taleo, example.com.", max_length=30)
    li_titles_per_run: int | None = F(4, "Job titles searched per run", "LinkedIn", "search", "A run searches this many of your titles (every city), then the next run takes the next ones, so every title gets its turn without one run taking an hour.", ge=1, le=15)
    li_max_applications_per_day: int | None = F(15, "LinkedIn applications per day (0 = no limit)", "LinkedIn", "search", "Keep this low: LinkedIn restricts accounts that look automated.", ge=0, le=200)
    li_max_applications_per_run: int | None = F(5, "LinkedIn applications per run (0 = no limit)", "LinkedIn", "search", ge=0, le=100)
    # --- Naukri profile refresh ---
    refresh_every_minutes: int | None = F(30, "Refresh my Naukri profile every (minutes)", "Naukri profile refresh", "profile_update", "Before applying, the agent re-saves your headline and summary with a trailing '.' added or removed (same words) so recruiters see a freshly updated profile. 0 = before every run.", ge=0, le=1440)
    # --- control ---
    enabled: bool | None = F(True, "Enabled", "Safety", "overrides")

    @field_validator("preferred_locations", "locations", "keywords", "exclude_keywords", "company_blacklist", "company_whitelist", "li_keywords", "li_locations", "li_work_modes", "li_experience_levels", "li_skip_sites", mode="before")
    @classmethod
    def _clean_list(cls, v: Any) -> Any:
        if v is None:
            return v
        if isinstance(v, str):
            v = v.split(",")
        out = [str(x).strip() for x in v if str(x).strip()]
        if any(len(x) > 80 for x in out):
            raise ValueError("items must be shorter than 80 characters")
        return list(dict.fromkeys(out))

    @field_validator("date_of_birth")
    @classmethod
    def _dob(cls, v: str | None) -> str | None:
        if v in (None, ""):
            return v
        from datetime import date
        try:
            d = date.fromisoformat(v)
        except ValueError as e:
            raise ValueError("use the format YYYY-MM-DD") from e
        if d >= date.today():
            raise ValueError("date of birth must be in the past")
        return v

    @model_validator(mode="after")
    def _range(self) -> "ProfileParams":
        if self.experience_min is not None and self.experience_max is not None and self.experience_min > self.experience_max:
            raise ValueError("experience_min cannot be greater than experience_max")
        return self


def params_schema() -> list[dict[str, Any]]:
    """Field descriptors for the frontend form: key, label, type, default, bounds, group, help."""
    out = []
    for key, f in ProfileParams.model_fields.items():
        extra = f.json_schema_extra or {}
        kind = {"float": "number", "int": "integer", "bool": "boolean", "str": "text"}.get(
            str(f.annotation).replace(" | None", "").replace("typing.", ""), "list" if "list" in str(f.annotation) else "text")
        bounds = {}
        for m in f.metadata:
            for attr in ("ge", "le", "max_length"):
                if hasattr(m, attr) and getattr(m, attr) is not None:
                    bounds[attr] = getattr(m, attr)
        out.append({"key": key, "label": f.title, "help": f.description or "", "type": kind, "default": extra.get("default"),
                    "group": extra.get("group", "Other"), "target": extra.get("target"), **bounds})
    return out


# --------------------------------------------------------------------------- #
# YAML helpers
# --------------------------------------------------------------------------- #
def _scalar(v: Any) -> str:
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return "null"
    if isinstance(v, list):
        return "[" + ", ".join(yaml.safe_dump(x, default_flow_style=True).strip().removesuffix("...").strip() for x in v) + "]"
    if isinstance(v, str):
        return yaml.safe_dump(v, default_flow_style=True, width=10_000).strip().removesuffix("...").strip()
    return str(v)


def set_field(text: str, key: str, value: Any) -> str:
    """Replace top-level `key: ...` keeping the rest of the file (and other comments); append if absent.
    A trailing '# TODO(user)' comment on that line is dropped because the owner just supplied the value."""
    line = f"{key}: {_scalar(value)}"
    # the key's line plus any block-style continuation lines (indented, or '- item' at column 0)
    rx = re.compile(rf"^{re.escape(key)}:[^\n]*(?:\n(?:[ \t]+[^\n]*|-[ \t][^\n]*))*", re.M)
    return rx.sub(lambda _m: line, text, count=1) if rx.search(text) else text.rstrip("\n") + f"\n{line}\n"


def _load(path: Path) -> dict[str, Any]:
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


# --------------------------------------------------------------------------- #
# Store
# --------------------------------------------------------------------------- #
class ProfileStore:
    def __init__(self, profiles_dir: str | Path) -> None:
        self.root = Path(profiles_dir)

    def folder(self, name: str) -> Path:
        d = (self.root / safe_name(name)).resolve()
        if self.root.resolve() not in d.parents:
            raise ConfigError("invalid profile name")
        return d

    def exists(self, name: str) -> bool:
        return self.folder(name).is_dir()

    # ---- create / delete ------------------------------------------------------ #
    def create(self, name: str, display_name: str = "", params: ProfileParams | None = None) -> Path:
        d = self.folder(name)
        if d.exists():
            raise ConfigError(f"profile '{d.name}' already exists")
        d.mkdir(parents=True)
        tpl = (self.root / "_template" / "profile_data.yaml")
        text = tpl.read_text(encoding="utf-8") if tpl.exists() else "name: Your Name\ntotal_experience_years: 0\n"
        text = set_field(text, "name", display_name or d.name.replace("_", " "))
        (d / "profile_data.yaml").write_text(text, encoding="utf-8")
        (d / "overrides.yaml").write_text("{}\n", encoding="utf-8")
        env = d / ".env"
        env.write_text("NAUKRI_EMAIL=\nNAUKRI_PASSWORD=\n", encoding="utf-8")
        env.chmod(0o600)
        if params:
            self.update(d.name, params)
        return d

    def delete(self, name: str) -> Path:
        """Never destroys data: the folder is renamed to _deleted_<timestamp>_<name> (ignored by discovery)."""
        d = self.folder(name)
        if not d.is_dir():
            raise ConfigError(f"unknown profile '{name}'")
        dest = d.parent / f"_deleted_{datetime.now():%Y%m%d%H%M%S}_{d.name}"
        shutil.move(str(d), str(dest))
        return dest

    # ---- params ---------------------------------------------------------------- #
    def read(self, name: str) -> dict[str, Any]:
        """Effective values + which ones are still defaults."""
        d = self.folder(name)
        prof = _load(d / "profile_data.yaml")
        ov = _load(d / "overrides.yaml")
        search = ov.get("search") or {}
        base = SearchCfg()
        pd = ProfileData(**{"total_experience_years": 0, **prof}) if prof else ProfileData(name=d.name, total_experience_years=0)
        values: dict[str, Any] = {
            "current_ctc_lpa": pd.current_ctc_lpa, "expected_ctc_lpa": pd.expected_ctc_lpa, "notice_period_days": pd.notice_period_days,
            "serving_notice": pd.serving_notice, "willing_to_relocate": pd.willing_to_relocate, "location": pd.location,
            "preferred_locations": pd.preferred_locations or ([pd.location] if pd.location else []), "notes": pd.notes,
            "address_line": pd.address_line, "city": pd.city, "state": pd.state, "pincode": pd.pincode, "gender": pd.gender,
            "date_of_birth": pd.date_of_birth,
            "enabled": bool(ov.get("enabled", True)),
        }
        for k in ("keywords", "locations", "experience_min", "experience_max", "salary_min_lpa", "min_match_score", "exclude_keywords",
                  "company_blacklist", "company_whitelist", "whitelist_only", "li_enabled", "li_keywords", "li_locations", "li_work_modes",
                  "li_experience_levels", "li_easy_apply", "li_external_apply", "li_create_accounts", "li_skip_sites", "li_titles_per_run", "li_max_applications_per_day", "li_max_applications_per_run",
                  "apply_on_company_site", "external_create_accounts", "external_mode", "max_applications_per_day", "max_applications_per_run"):
            values[k] = search.get(k, getattr(base, k, None))
        pu = ov.get("profile_update") or {}
        values["refresh_every_minutes"] = pu.get("refresh_every_minutes", ProfileUpdateCfg().refresh_every_minutes)
        fields = ProfileParams.model_fields
        defaulted = [k for k in values if k != "enabled" and (
            ((fields[k].json_schema_extra or {}).get("target") == "profile" and k not in prof)
            or ((fields[k].json_schema_extra or {}).get("target") == "search" and k not in search)
            or ((fields[k].json_schema_extra or {}).get("target") == "profile_update" and k not in pu))]
        return {"values": values, "defaulted": defaulted, "display_name": pd.name}

    def update(self, name: str, params: ProfileParams) -> dict[str, Any]:
        d = self.folder(name)
        if not d.is_dir():
            raise ConfigError(f"unknown profile '{name}'")
        patch = params.model_dump(exclude_unset=True)
        fields = ProfileParams.model_fields
        prof_path, ov_path = d / "profile_data.yaml", d / "overrides.yaml"
        text = prof_path.read_text(encoding="utf-8") if prof_path.exists() else f"name: {d.name}\ntotal_experience_years: 0\n"
        ov = _load(ov_path)
        for key, val in patch.items():
            target = (fields[key].json_schema_extra or {}).get("target")
            if target == "profile":
                if val is None:  # "reset to default": remove the key so the default applies again
                    text = re.sub(rf"^{re.escape(key)}:.*\n?", "", text, flags=re.M)
                else:
                    text = set_field(text, key, val)
                    text = re.sub(rf"^({re.escape(key)}:.*?)\s*#\s*TODO\(user\).*$", r"\1", text, flags=re.M)
            elif target == "profile_update":
                u = ov.setdefault("profile_update", {})
                if val is None:
                    u.pop(key, None)
                else:
                    u[key] = val
            elif target == "search":
                s = ov.setdefault("search", {})
                if val is None:
                    s.pop(key, None)
                else:
                    s[key] = val
            else:
                if val is None:
                    ov.pop(key, None)
                else:
                    ov[key] = val
        if not (ov.get("search") or {}):
            ov.pop("search", None)
        if not (ov.get("profile_update") or {}):
            ov.pop("profile_update", None)
        ProfileData(**{"total_experience_years": 0, **(yaml.safe_load(text) or {})})  # never save an invalid profile
        prof_path.write_text(text, encoding="utf-8")
        ov_path.write_text(yaml.safe_dump(ov, sort_keys=False, allow_unicode=True), encoding="utf-8")
        return self.read(name)

    # ---- credentials (write-only) ------------------------------------------------- #
    def set_credentials(self, name: str, email: str, password: str, platform: str = "naukri") -> None:
        """Write one platform's login into the user's private .env, keeping the other platform's login untouched."""
        if "\n" in email + password or "\r" in email + password:
            raise ConfigError("credentials must be single-line")
        if platform not in ("naukri", "linkedin"):
            raise ConfigError(f"unknown platform '{platform}'")
        pre = platform.upper()
        env = self.folder(name) / ".env"
        keep = [ln for ln in (env.read_text(encoding="utf-8").splitlines() if env.exists() else [])
                if ln.strip() and not ln.startswith((f"{pre}_EMAIL=", f"{pre}_PASSWORD="))]
        env.write_text("\n".join([*keep, f"{pre}_EMAIL={email}", f"{pre}_PASSWORD={_quote(password)}"]) + "\n", encoding="utf-8")
        env.chmod(0o600)

    # ---- company-site account details + Gmail address (the same per-user .env share/.env.example describes) ---------- #
    def account_settings(self, name: str) -> dict:
        """What this user's own .env holds for company-site accounts. Passwords are never returned, only whether one is set; `sources` says where
        the value in use comes from (the user's file, the shared share/.env, or the environment)."""
        from app.user_env import UserEnv
        folder = self.folder(name)
        env = dotenv_values(folder / ".env") if (folder / ".env").exists() else {}
        ue = UserEnv(folder)
        return {"values": {k: env.get(k) or "" for k in ACCOUNT_PLAIN},
                "secrets": {k: bool(ue.get(k)) for k in ACCOUNT_SECRET},
                "sources": {k: ue.source(k) for k in (*ACCOUNT_PLAIN, *ACCOUNT_SECRET)}}

    def set_account_settings(self, name: str, values: dict[str, str], secrets: dict[str, str], clear: list[str]) -> None:
        """Merge into the user's private .env (chmod 600), leaving every other line (the Naukri / LinkedIn logins) untouched.
        A plain value that is empty removes the line (back to share/.env or the default); a secret that is empty keeps what is saved."""
        for k in [*values, *secrets, *clear]:
            if k not in (*ACCOUNT_PLAIN, *ACCOUNT_SECRET):
                raise ConfigError(f"unknown setting '{k}'")
        for v in [*values.values(), *secrets.values()]:
            if "\n" in v or "\r" in v or len(v) > 200:
                raise ConfigError("values must be single-line and under 200 characters")
        for k in ("SITE_ACCOUNT_EMAIL", "GMAIL_ADDRESS"):
            if values.get(k) and not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", values[k].strip()):
                raise ConfigError(f"{k} must be an email address")
        env = self.folder(name) / ".env"
        lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
        drop = {k for k, v in values.items() if not v.strip()} | set(clear) | {k for k, v in secrets.items() if v.strip()} | {k for k, v in values.items() if v.strip()}
        keep = [ln for ln in lines if ln.strip() and ln.split("=", 1)[0].strip() not in drop]
        keep += [f"{k}={v.strip()}" for k, v in values.items() if v.strip()]
        keep += [f"{k}={_quote(v.strip())}" for k, v in secrets.items() if v.strip()]
        env.write_text("\n".join(keep) + "\n", encoding="utf-8")
        env.chmod(0o600)

    def credentials_status(self, name: str) -> dict[str, bool]:
        env = self.folder(name) / ".env"
        v = dotenv_values(env) if env.exists() else {}
        return {"email_set": bool(v.get("NAUKRI_EMAIL")), "password_set": bool(v.get("NAUKRI_PASSWORD")),
                "linkedin_email_set": bool(v.get("LINKEDIN_EMAIL")), "linkedin_password_set": bool(v.get("LINKEDIN_PASSWORD"))}


ACCOUNT_PLAIN = ("SITE_ACCOUNT_EMAIL", "SITE_ACCOUNT_USERNAME", "SITE_ACCOUNT_PHONE", "GMAIL_ADDRESS")
ACCOUNT_SECRET = ("SITE_ACCOUNT_PASSWORD", "GMAIL_APP_PASSWORD")


def _quote(v: str) -> str:
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
