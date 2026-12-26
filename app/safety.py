"""Circuit breaker persisted in the DB so restarts / cron-style runs respect the cooldown."""
from __future__ import annotations

import logging
import time

from app.config import SafetyCfg
from app.db.repository import Repository

log = logging.getLogger(__name__)


class CircuitBreaker:
    def __init__(self, repo: Repository, cfg: SafetyCfg, scope: str = "") -> None:
        """scope = profile name: each user has an independent breaker (one user's block must not pause the others).
        scope="" keeps the legacy global keys."""
        self.repo, self.cfg = repo, cfg
        self._p = f"breaker:{scope}:" if scope else "breaker:"

    @property
    def open_until(self) -> float:
        return float(self.repo.kv_get(self._p + "open_until", "0") or 0)

    def is_open(self) -> bool:
        return time.time() < self.open_until

    def remaining_hours(self) -> float:
        return max(0.0, (self.open_until - time.time()) / 3600)

    def record_success(self) -> None:
        self.repo.kv_set(self._p + "failures", "0")

    def record_failure(self, reason: str, severe: bool = False, cooldown_hours: float | None = None) -> bool:
        """Count a failure. Returns True if this call opened the breaker (severe = suspected block)."""
        n = int(self.repo.kv_get(self._p + "failures", "0") or 0) + 1
        self.repo.kv_set(self._p + "failures", str(n))
        if severe or n >= self.cfg.breaker_failure_threshold:
            hours = cooldown_hours if cooldown_hours is not None else self.cfg.breaker_cooldown_hours
            self.repo.kv_set(self._p + "open_until", str(time.time() + hours * 3600))
            self.repo.kv_set(self._p + "failures", "0")
            log.error("circuit breaker OPEN for %.1fh: %s", hours, reason)
            return True
        return False

    def reset(self) -> None:
        self.repo.kv_set(self._p + "open_until", "0")
        self.repo.kv_set(self._p + "failures", "0")
