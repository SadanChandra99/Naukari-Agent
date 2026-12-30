"""Exception hierarchy used across the agent."""
from __future__ import annotations


class AgentError(Exception):
    """Base class for all agent errors."""


class ConfigError(AgentError):
    """Invalid or missing configuration / credentials."""


class BlockedError(AgentError):
    """Naukri appears to have blocked / rate-limited us. Trips the circuit breaker."""


class RateLimited(BlockedError):
    """HTTP 429: a temporary 'slow down', not an account restriction. Pauses only for `cooldown_hours` (short), then the run resumes."""

    def __init__(self, msg: str, cooldown_hours: float = 0.5) -> None:
        super().__init__(msg)
        self.cooldown_hours = cooldown_hours


class ChallengeRequired(AgentError):
    """CAPTCHA / OTP needs a human."""


class PageLoadError(AgentError):
    """A Naukri page kept showing 'Oops! Something went wrong' even after reloads / alternate URLs."""


class BrowserUnavailable(AgentError):
    """The browser could not be started or reached (Chrome not running, Chromium missing ...). Our own setup problem, NOT a block by the
    site, so it never counts toward the circuit breaker and is never retried as if the site were at fault."""


class CircuitOpen(AgentError):
    """Circuit breaker is open; runs are suspended."""


class LLMError(AgentError):
    """A single LLM call failed."""


class LLMUnavailable(LLMError):
    """No LLM provider could answer."""


class SkipJob(AgentError):
    """Abort the current application (e.g. unanswerable question + skip policy)."""


class PauseForHuman(AgentError):
    """A question needs human input; leave the job for review."""
