from __future__ import annotations

import os

import httpx

from app.config import TelegramCfg


class TelegramChannel:
    name = "telegram"

    def __init__(self, cfg: TelegramCfg) -> None:
        self.token = os.environ.get(cfg.bot_token_env, "")
        self.chat_id = os.environ.get(cfg.chat_id_env, "")

    async def send(self, title: str, body: str) -> None:
        if not (self.token and self.chat_id):
            raise RuntimeError("telegram token/chat id env vars not set")
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.post(f"https://api.telegram.org/bot{self.token}/sendMessage",
                             json={"chat_id": self.chat_id, "text": f"{title}\n{body}"[:4000]})
            r.raise_for_status()
