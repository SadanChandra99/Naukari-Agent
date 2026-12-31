"""Per-site memory: after a successful run, remember the high-level path so the next job on the same host needs fewer LLM calls.

Stored in <user folder>/agent_apply/playbooks.json. It holds button / field LABELS only, never a typed value, a password or a token.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date
from pathlib import Path


def norm(label: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", (label or "").lower()).strip()[:60]


class Playbook:
    def __init__(self, folder: Path | None) -> None:
        self.path = folder / "agent_apply" / "playbooks.json" if folder else None

    def _all(self) -> dict:
        if self.path is None:
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def load(self, host: str) -> dict:
        return self._all().get(host) or {}

    def record(self, host: str, steps: list[str], entry_clicks: list[str], fields: list[str]) -> None:
        if self.path is None or not host:
            return
        data = self._all()
        old = data.get(host) or {}
        data[host] = {"steps": steps[-30:], "entry_clicks": entry_clicks[:3], "fields": sorted(set(fields))[:60],
                      "successes": int(old.get("successes", 0)) + 1, "updated": date.today().isoformat()}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.chmod(self.path, 0o600)

    @staticmethod
    def describe(entry: dict) -> str:
        return "\n".join(f"- {s}" for s in (entry.get("steps") or [])[-15:])
