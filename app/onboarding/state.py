"""Per-user onboarding state machine, persisted in <user folder>/onboarding_state.json so restarts resume safely."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

STATES = ["new", "extracted", "awaiting_credentials", "login_failed", "logged_in", "profile_populated",
          "awaiting_approval", "applying", "challenge", "error"]


class OnboardingState:
    def __init__(self, folder: Path) -> None:
        self.path = folder / "onboarding_state.json"
        self.d: dict[str, Any] = json.loads(self.path.read_text()) if self.path.exists() else {"state": "new", "history": []}

    @property
    def state(self) -> str:
        return self.d["state"]

    def set(self, state: str, **info: Any) -> None:
        assert state in STATES, state
        self.d["state"] = state
        self.d.update(info)
        self.d["history"].append({"state": state, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                  **{k: v for k, v in info.items() if k == "note"}})
        self.d["history"] = self.d["history"][-30:]
        self.path.write_text(json.dumps(self.d, indent=2, default=str), encoding="utf-8")
