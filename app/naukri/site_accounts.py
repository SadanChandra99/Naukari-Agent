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
from app.user_env import UserEnv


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
    """Accounts on company sites. Where an account comes from (first hit wins):
    SITE_<HOST>_EMAIL / SITE_<HOST>_PASSWORD (+ _USERNAME) in the environment, the user's .env or share/.env  ->  an existing account the user told us about
    (sign in, never create);  otherwise site_accounts.json (accounts this agent created).  New accounts use SITE_ACCOUNT_EMAIL / SITE_ACCOUNT_PASSWORD
    (a fixed password, optional) / _USERNAME / _PHONE when set, else the profile email and a generated password."""

    def __init__(self, folder: str | Path, env: UserEnv | None = None) -> None:
        self.path = Path(folder) / "site_accounts.json"
        self.env = env or UserEnv(folder)

    def default_email(self) -> str:
        return self.env.get("SITE_ACCOUNT_EMAIL")

    def extras(self, url: str) -> dict[str, str]:
        """Optional username / phone to type when a sign-up form asks for them."""
        host = site_key(url)
        out = {"username": self.env.site(host, "username") or self.env.get("SITE_ACCOUNT_USERNAME"), "phone": self.env.get("SITE_ACCOUNT_PHONE")}
        return {k: v for k, v in out.items() if v}

    def _load(self) -> dict[str, dict[str, str]]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def get(self, url: str) -> dict[str, str] | None:
        host = site_key(url)
        if pw := self.env.site(host, "password"):  # an account the user already has on this site: sign in with it
            email = self.env.site(host, "email") or self.default_email()
            register_secret(pw)
            return {"email": email, "password": pw, "source": "env", **self.extras(url)}
        acc = self._load().get(host)
        if acc:
            register_secret(acc.get("password", ""))
        return acc

    def create(self, url: str, email: str) -> dict[str, str]:
        """Generate + persist BEFORE submitting the sign-up form, so the password is never lost."""
        fixed = self.env.get("SITE_ACCOUNT_PASSWORD")  # optional: the user chose to reuse one password for new accounts
        acc = {"email": self.default_email() or email, "password": fixed or new_password(), **self.extras(url)}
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
