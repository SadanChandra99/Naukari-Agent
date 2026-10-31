from __future__ import annotations

import asyncio
import os
import smtplib
from email.message import EmailMessage

from app.config import EmailCfg


class EmailChannel:
    name = "email"

    def __init__(self, cfg: EmailCfg) -> None:
        self.cfg = cfg

    def _send_sync(self, title: str, body: str) -> None:
        c = self.cfg
        user, pw = os.environ.get(c.username_env, ""), os.environ.get(c.password_env, "")
        if not (c.to_addrs and (c.from_addr or user)):
            raise RuntimeError("email from/to not configured")
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = title, c.from_addr or user, ", ".join(c.to_addrs)
        msg.set_content(body or title)
        with smtplib.SMTP(c.smtp_host, c.smtp_port, timeout=20) as s:
            if c.use_tls:
                s.starttls()
            if user:
                s.login(user, pw)
            s.send_message(msg)

    async def send(self, title: str, body: str) -> None:
        await asyncio.to_thread(self._send_sync, title, body)
