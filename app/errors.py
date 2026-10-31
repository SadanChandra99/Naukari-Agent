"""Exception hierarchy used across the agent."""
from __future__ import annotations


class AgentError(Exception):
    """Base class for all agent errors."""


class ConfigError(AgentError):
    """Invalid or missing configuration / credentials."""


class BlockedError(AgentError):
    """Naukri appears to have blocked / rate-limited us. Trips the circuit breaker."""


class ChallengeRequired(AgentError):
    """CAPTCHA / OTP needs a human."""


class PageLoadError(AgentError):
    """A Naukri page kept showing 'Oops! Something went wrong' even after reloads / alternate URLs."""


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
