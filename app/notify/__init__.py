"""Notification fan-out. Channels are optional; failures never break a run."""
from __future__ import annotations

import logging
from typing import Protocol

from app.config import NotifyCfg

log = logging.getLogger(__name__)


class Channel(Protocol):
    name: str

    async def send(self, title: str, body: str) -> None: ...


class Notifier:
    def __init__(self, cfg: NotifyCfg) -> None:
        from app.notify.email import EmailChannel
        from app.notify.slack import SlackChannel
        from app.notify.telegram import TelegramChannel

        self.cfg = cfg
        self.channels: list[Channel] = []
        if cfg.telegram.enabled:
            self.channels.append(TelegramChannel(cfg.telegram))
        if cfg.slack.enabled:
            self.channels.append(SlackChannel(cfg.slack))
        if cfg.email.enabled:
            self.channels.append(EmailChannel(cfg.email))

    async def notify(self, event: str, title: str, body: str = "") -> None:
        log.info("notify[%s] %s", event, title, extra={"ctx": {"event": event}})
        if event not in self.cfg.events:
            return
        for ch in self.channels:
            try:
                await ch.send(f"[naukri-agent] {title}", body)
            except Exception as e:  # noqa: BLE001 - notifications must never crash the agent
                log.warning("notification via %s failed: %s", ch.name, type(e).__name__)
