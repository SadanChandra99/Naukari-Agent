from __future__ import annotations

import os

import httpx

from app.config import SlackCfg


class SlackChannel:
    name = "slack"

    def __init__(self, cfg: SlackCfg) -> None:
        self.url = os.environ.get(cfg.webhook_url_env, "")

    async def send(self, title: str, body: str) -> None:
        if not self.url:
            raise RuntimeError("slack webhook env var not set")
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(self.url, json={"text": f"*{title}*\n{body}"[:3500]})
            r.raise_for_status()
