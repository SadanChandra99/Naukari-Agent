"""Per-user accounts on company career sites (needed when an employer's form requires 'create an account').

Stored in <user folder>/site_accounts.json (chmod 600), keyed by site host. The password is generated here, never reused
from Naukri, and registered with the log redactor. A human is still needed for email verification / OTP / CAPTCHA.
"""
from __future__ import annotations

import json
import os
import secrets
import string
from pathlib import Path
from urllib.parse import urlparse

from app.logging_setup import register_secret


def site_key(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def new_password() -> str:
    """16 chars with upper, lower, digit and symbol (most sites' policies)."""
    sets = [string.ascii_uppercase, string.ascii_lowercase, string.digits, "!@#$%&*?"]
    chars = [secrets.choice(s) for s in sets] + [secrets.choice("".join(sets)) for _ in range(12)]
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)


class SiteAccounts:
    def __init__(self, folder: str | Path) -> None:
        self.path = Path(folder) / "site_accounts.json"

    def _load(self) -> dict[str, dict[str, str]]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def get(self, url: str) -> dict[str, str] | None:
        acc = self._load().get(site_key(url))
        if acc:
            register_secret(acc.get("password", ""))
        return acc

    def create(self, url: str, email: str) -> dict[str, str]:
        """Generate + persist BEFORE submitting the sign-up form, so the password is never lost."""
        acc = {"email": email, "password": new_password()}
        data = self._load()
        data[site_key(url)] = acc
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.chmod(self.path, 0o600)
        register_secret(acc["password"])
        return acc

    def forget(self, url: str) -> None:
        data = self._load()
        if data.pop(site_key(url), None) is not None:
            self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
