"""Read / write one user's editable parameters (the single place the API, CLI scripts and UI all go through).

Storage (per user, in config/profiles/<name>/):
  profile_data.yaml  - facts the agent answers with: CTC, notice period, relocation, locations ... (comments preserved)
  overrides.yaml     - how it searches / whether it may apply live: `search:` overrides, `approved:`, `enabled:`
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

from app.config import DEFAULT_CTC_LPA, ProfileData, SearchCfg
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
    current_ctc_lpa: float | None = F(DEFAULT_CTC_LPA, "Current CTC (LPA)", "Your details", "profile", "Annual salary in lakhs.", ge=0, le=500)
    expected_ctc_lpa: float | None = F("same as current", "Expected CTC (LPA)", "Your details", "profile", "Leave empty to use your current CTC.", ge=0, le=500)
    notice_period_days: int | None = F(0, "Notice period (days)", "Your details", "profile", "0 = immediate joiner.", ge=0, le=180)
    serving_notice: bool | None = F(False, "Currently serving notice", "Your details", "profile")
    willing_to_relocate: bool | None = F(True, "Willing to relocate", "Your details", "profile")
    location: str | None = F("Hyderabad", "Current city", "Your details", "profile", max_length=60)
    preferred_locations: list[str] | None = F(["Hyderabad"], "Preferred locations (first = primary)", "Where to apply", "profile", max_length=10)
    # --- search ---
    keywords: list[str] | None = F([], "Job titles / keywords", "What to apply for", "search", "e.g. Java Developer, Backend Engineer.", max_length=15)
    locations: list[str] | None = F(["Hyderabad"], "Search locations (first = primary)", "Where to apply", "search", max_length=10)
    experience_min: float | None = F(0, "Min experience (years)", "What to apply for", "search", ge=0, le=40)
    experience_max: float | None = F(40, "Max experience (years)", "What to apply for", "search", ge=0, le=40)
    salary_min_lpa: float | None = F(None, "Minimum salary (LPA)", "What to apply for", "search", "Skip jobs that state a lower salary.", ge=0, le=500)
    min_match_score: int | None = F(70, "Minimum match score (0-100)", "What to apply for", "search", "Higher = fewer, better-matching jobs.", ge=0, le=100)
    exclude_keywords: list[str] | None = F([], "Words to avoid in titles", "What to apply for", "search", max_length=30)
    company_blacklist: list[str] | None = F([], "Never apply to these companies", "What to apply for", "search", max_length=100)
    apply_on_company_site: bool | None = F(True, "Also apply on company websites", "Limits", "search")
    max_applications_per_day: int | None = F(0, "Max applications per day (0 = no limit)", "Limits", "search", ge=0, le=1000)
    max_applications_per_run: int | None = F(0, "Max applications per run (0 = no limit)", "Limits", "search", ge=0, le=1000)
    # --- control ---
    approved: bool | None = F(False, "Allowed to apply for real", "Safety", "overrides", "Off = dry-run only (nothing is submitted).")
    enabled: bool | None = F(True, "Enabled", "Safety", "overrides")

    @field_validator("preferred_locations", "locations", "keywords", "exclude_keywords", "company_blacklist", mode="before")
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
        (d / "overrides.yaml").write_text("approved: false\n", encoding="utf-8")  # dry-run until the owner approves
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
            "preferred_locations": pd.preferred_locations or [pd.location],
            "approved": bool(ov.get("approved", True)), "enabled": bool(ov.get("enabled", True)),
        }
        for k in ("keywords", "locations", "experience_min", "experience_max", "salary_min_lpa", "min_match_score", "exclude_keywords",
                  "company_blacklist", "apply_on_company_site", "max_applications_per_day", "max_applications_per_run"):
            values[k] = search.get(k, getattr(base, k, None))
        fields = ProfileParams.model_fields
        defaulted = [k for k in values if k not in ("approved", "enabled") and (
            ((fields[k].json_schema_extra or {}).get("target") == "profile" and k not in prof)
            or ((fields[k].json_schema_extra or {}).get("target") == "search" and k not in search))]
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
        ProfileData(**{"total_experience_years": 0, **(yaml.safe_load(text) or {})})  # never save an invalid profile
        prof_path.write_text(text, encoding="utf-8")
        ov_path.write_text(yaml.safe_dump(ov, sort_keys=False, allow_unicode=True), encoding="utf-8")
        return self.read(name)

    # ---- credentials (write-only) ------------------------------------------------- #
    def set_credentials(self, name: str, email: str, password: str) -> None:
        if "\n" in email + password or "\r" in email + password:
            raise ConfigError("credentials must be single-line")
        env = self.folder(name) / ".env"
        env.write_text(f"NAUKRI_EMAIL={email}\nNAUKRI_PASSWORD={_quote(password)}\n", encoding="utf-8")
        env.chmod(0o600)

    def credentials_status(self, name: str) -> dict[str, bool]:
        env = self.folder(name) / ".env"
        v = dotenv_values(env) if env.exists() else {}
        return {"email_set": bool(v.get("NAUKRI_EMAIL")), "password_set": bool(v.get("NAUKRI_PASSWORD"))}


def _quote(v: str) -> str:
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'
