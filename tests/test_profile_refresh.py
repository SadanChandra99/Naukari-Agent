"""The Naukri refresh adds / removes a trailing '.' based on the text that is saved on the page right now."""
from __future__ import annotations

from app.naukri.profile_updater import ProfileUpdater


class _Repo:
    def __init__(self) -> None:
        self.n = 0

    def kv_incr(self, key: str) -> int:
        self.n += 1
        return self.n


def _u() -> ProfileUpdater:
    u = ProfileUpdater.__new__(ProfileUpdater)
    u.repo = _Repo()
    return u


def test_period_is_toggled_from_what_is_saved_not_from_a_counter() -> None:
    u = _u()
    assert u._next_text("me", "headline", [], "Senior Java Developer") == "Senior Java Developer."
    assert u._next_text("me", "headline", [], "Senior Java Developer.") == "Senior Java Developer"
    # a save that failed last time cannot leave the toggle out of step: the page text decides
    assert u._next_text("me", "headline", [], "Senior Java Developer") == "Senior Java Developer."
    assert u._next_text("me", "summary", [], "") is None  # nothing saved, nothing configured: never invents text


def test_a_single_configured_variant_toggles_too_and_two_or_more_rotate() -> None:
    u = _u()
    assert u._next_text("me", "headline", ["Java Developer"], "Java Developer") == "Java Developer."
    assert u._next_text("me", "headline", ["Java Developer"], "Backend Dev") == "Java Developer"  # not saved yet: write it
    got = {u._next_text("me", "headline", ["A dev", "B dev"], "x") for _ in range(4)}
    assert got == {"A dev", "B dev"}


def test_a_run_refreshes_the_profile_before_it_searches_or_applies(repo, monkeypatch, tmp_path) -> None:
    import asyncio
    import time
    from pathlib import Path

    from app import agent as agent_mod
    from app.config import load_settings

    root = Path(__file__).resolve().parent.parent
    s = load_settings(root / "config" / "config.example.yaml", env={})
    s.context_file = str(root / "CONTEXT.md")
    a = agent_mod.Agent(s, repo=repo, notifier=None, llm=None)
    order: list[str] = []

    class _Session:
        def __init__(self, *_a) -> None: ...
        async def __aenter__(self): return self  # noqa: ANN201
        async def __aexit__(self, *_e) -> None: ...

    async def login(*_a) -> None: ...
    async def update(session, profile, data) -> str:  # noqa: ANN001
        order.append("update")
        repo.kv_set(f"profile_refreshed_at:{profile.name}", str(time.time()))
        return "profile update: edit_headline=done"
    async def search(*_a) -> str:
        order.append("search"); return "s"
    async def apply(*_a) -> str:
        order.append("apply"); return "a"

    monkeypatch.setattr(agent_mod, "NaukriSession", _Session)
    monkeypatch.setattr(agent_mod, "ensure_login", login)
    monkeypatch.setattr(a, "_update", update)
    monkeypatch.setattr(a, "_search", search)
    monkeypatch.setattr(a, "_apply", apply)
    monkeypatch.setattr(a, "_applied_var", type("V", (), {"get": staticmethod(lambda: 0)})())
    monkeypatch.setattr(type(s), "load_profile_data", lambda self, p: object())
    monkeypatch.setattr(type(s), "live", lambda self, p, d=None: (p, d, None))  # re-reading preferences is covered in test_live_preferences
    prof = type("P", (), {"name": "jane", "profile_update": {}, "search": {}})()
    monkeypatch.setattr(type(s), "effective_update", lambda self, p: type(s.profile_update)(refresh_every_minutes=30))
    monkeypatch.setattr(type(s), "effective_search", lambda self, p: type("C", (), {"max_cycles_per_run": 1})())

    asyncio.run(a._run_once("cycle", prof))
    assert order == ["update", "search", "apply"]          # due: refreshed first
    order.clear()
    asyncio.run(a._run_once("cycle", prof))
    assert order == ["search", "apply"]                    # refreshed a moment ago: not again until the user's interval has passed
