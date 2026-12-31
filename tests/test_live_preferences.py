"""Preferences saved in the UI while a run is going must apply to the very next job (no restart, no new run)."""
from __future__ import annotations

from pathlib import Path

from app.ai.matcher import Matcher
from app.config import load_settings
from app.jobs import JobPosting
from app.profile_store import ProfileParams, ProfileStore


def test_saved_changes_reach_a_running_job_loop(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "config" / "profiles"
    (root / "_template").mkdir(parents=True)
    (root / "_template" / "profile_data.yaml").write_text("name: T\ntotal_experience_years: 0\n")
    store = ProfileStore(root)
    store.create("Jane", "Jane", ProfileParams(expected_ctc_lpa=20, notice_period_days=60))
    s = load_settings(None)
    prof = s.get_profile("Jane")
    _, data, cfg = s.live(prof)
    assert data.expected_ctc_lpa == 20 and data.notice_period_days == 60 and "Acme" not in cfg.company_blacklist

    # the user edits preferences in the UI while the run is in progress (PUT /profiles/Jane -> store.update + refresh_settings)
    store.update("Jane", ProfileParams(expected_ctc_lpa=35, notice_period_days=15, company_blacklist=["Acme"]))
    fresh = load_settings(None)
    for name in type(fresh).model_fields:
        if name != "config_path":
            setattr(s, name, getattr(fresh, name))

    prof2, data2, cfg2 = s.live(prof, data)  # called with the OLD profile object, as a long run holds it
    assert data2.expected_ctc_lpa == 35 and data2.notice_period_days == 15
    assert "Acme" in cfg2.company_blacklist
    job = JobPosting(job_id="1", title="Java Developer", company="Acme Corp", url="u", description="")
    assert Matcher.preference_conflict(job, cfg2).startswith("company blacklisted")
    assert Matcher.preference_conflict(job, cfg) == ""


def test_apply_only_to_chosen_companies_can_be_switched_on_mid_run(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "config" / "profiles"
    (root / "_template").mkdir(parents=True)
    (root / "_template" / "profile_data.yaml").write_text("name: T\ntotal_experience_years: 0\n")
    store = ProfileStore(root)
    store.create("Jane", "Jane", ProfileParams())
    s = load_settings(None)
    prof = s.get_profile("Jane")
    _, data, cfg = s.live(prof)
    globex = JobPosting(job_id="2", title="Java Developer", company="Globex", url="u", description="")
    assert Matcher.preference_conflict(globex, cfg) == ""  # nothing restricted yet

    store.update("Jane", ProfileParams(company_whitelist=["Acme"], whitelist_only=True))
    fresh = load_settings(None)
    for name in type(fresh).model_fields:
        if name != "config_path":
            setattr(s, name, getattr(fresh, name))
    _, _, cfg2 = s.live(prof, data)
    assert Matcher.preference_conflict(globex, cfg2) == "company not in whitelist"
    acme = JobPosting(job_id="3", title="Java Developer", company="Acme Corp", url="u", description="")
    assert Matcher.preference_conflict(acme, cfg2) == ""
    assert store.read("Jane")["values"]["whitelist_only"] is True


def test_a_run_rereads_preferences_before_each_search_and_each_apply(repo, monkeypatch) -> None:
    import asyncio

    from app import agent as agent_mod

    root = Path(__file__).resolve().parent.parent
    s = load_settings(root / "config" / "config.example.yaml", env={})
    s.context_file = str(root / "CONTEXT.md")
    a = agent_mod.Agent(s, repo=repo, notifier=None, llm=None)
    seen: list[str] = []

    class _Session:
        def __init__(self, *_a) -> None: ...
        async def __aenter__(self): return self  # noqa: ANN201
        async def __aexit__(self, *_e) -> None: ...

    async def login(*_a) -> None: ...
    async def search(*_a) -> str:
        seen.append("search"); return "s"
    async def apply(*_a) -> str:
        seen.append("apply"); return "a"
    monkeypatch.setattr(agent_mod, "NaukriSession", _Session)
    monkeypatch.setattr(agent_mod, "ensure_login", login)
    monkeypatch.setattr(a, "_search", search)
    monkeypatch.setattr(a, "_apply", apply)
    monkeypatch.setattr(a, "refresh_due", lambda p: False)
    monkeypatch.setattr(a, "_applied_var", type("V", (), {"get": staticmethod(lambda: 0)})())
    prof = type("P", (), {"name": "jane"})()
    monkeypatch.setattr(type(s), "load_profile_data", lambda self, p: object())
    monkeypatch.setattr(type(s), "effective_search", lambda self, p: type("C", (), {"max_cycles_per_run": 1})())
    monkeypatch.setattr(type(s), "live", lambda self, p, d=None: (seen.append("live") or (p, d, None)))
    asyncio.run(a._run_once("cycle", prof))
    assert seen == ["live", "search", "live", "apply"]
