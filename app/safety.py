"""Circuit breaker persisted in the DB so restarts / cron-style runs respect the cooldown."""
from __future__ import annotations

import logging
import time

from app.config import SafetyCfg
from app.db.repository import Repository

log = logging.getLogger(__name__)


class CircuitBreaker:
    def __init__(self, repo: Repository, cfg: SafetyCfg) -> None:
        self.repo, self.cfg = repo, cfg

    @property
    def open_until(self) -> float:
        return float(self.repo.kv_get("breaker:open_until", "0") or 0)

    def is_open(self) -> bool:
        return time.time() < self.open_until

    def remaining_hours(self) -> float:
        return max(0.0, (self.open_until - time.time()) / 3600)

    def record_success(self) -> None:
        self.repo.kv_set("breaker:failures", "0")

    def record_failure(self, reason: str, severe: bool = False) -> bool:
        """Count a failure. Returns True if this call opened the breaker (severe = suspected block)."""
        n = int(self.repo.kv_get("breaker:failures", "0") or 0) + 1
        self.repo.kv_set("breaker:failures", str(n))
        if severe or n >= self.cfg.breaker_failure_threshold:
            self.repo.kv_set("breaker:open_until", str(time.time() + self.cfg.breaker_cooldown_hours * 3600))
            self.repo.kv_set("breaker:failures", "0")
            log.error("circuit breaker OPEN for %.1fh: %s", self.cfg.breaker_cooldown_hours, reason)
            return True
        return False

    def reset(self) -> None:
        self.repo.kv_set("breaker:open_until", "0")
        self.repo.kv_set("breaker:failures", "0")
