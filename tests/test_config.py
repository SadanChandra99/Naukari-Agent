from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from app.config import ProfileCfg, load_settings
from app.errors import ConfigError

EXAMPLE = Path(__file__).resolve().parents[1] / "config" / "config.example.yaml"


def test_example_config_loads_local():
    s = load_settings(EXAMPLE, env={"APP_ENV": "local"})
    assert s.app_env == "local"
    assert s.active_profile in ["", *[x.name for x in s.profiles]]  # the example names no person (empty = the first user found)
    assert not hasattr(s.search, "dry_run")  # there is no dry-run mode: every run is live
    assert s.llm.provider == "ollama"
    assert s.storage.db_path.endswith("naukri_agent.db")


def test_cloud_overlay_forces_headless_and_hosted_llm():
    s = load_settings(EXAMPLE, env={"APP_ENV": "cloud", "NA_BROWSER__HEADLESS": "false"})
    assert s.browser.headless is True  # cloud can never be headed, even if overridden
    assert s.llm.provider == "groq" and s.llm.fallback_chain == ["gemini"]
    assert s.storage.db_path == "/data/naukri_agent.db"


def test_env_overrides_yaml_with_types():
    env = {"NA_SEARCH__MIN_MATCH_SCORE": "85", "NA_LLM__OLLAMA__MODEL": "qwen2.5:7b",
           "NA_SEARCH__KEYWORDS": "[Go Developer, Rust Developer]", "LLM_PROVIDER": "gemini"}
    s = load_settings(EXAMPLE, env=env)
    assert s.search.min_match_score == 85
    assert s.llm.ollama.model == "qwen2.5:7b"
    assert s.search.keywords == ["Go Developer", "Rust Developer"]
    assert s.llm.provider == "gemini"


def test_typo_in_yaml_is_rejected(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("search:\n  min_match_scor: 80\n")
    with pytest.raises(ConfigError):
        load_settings(p, env={})


def test_missing_file():
    with pytest.raises(ConfigError):
        load_settings("/nope/config.yaml", env={})


def test_credentials_from_env(monkeypatch):
    s = load_settings(EXAMPLE, env={})
    p = ProfileCfg(name="me")  # no folder: ignore any per-user .env; independent of users in this checkout
    monkeypatch.delenv("NAUKRI_PASSWORD_ME", raising=False)
    monkeypatch.delenv("NAUKRI_EMAIL_ME", raising=False)
    with pytest.raises(ConfigError):
        s.credentials(p)
    monkeypatch.setenv("NAUKRI_EMAIL_ME", "me@x.com")
    monkeypatch.setenv("NAUKRI_PASSWORD_ME", "secret")
    assert s.credentials(p) == ("me@x.com", "secret")


def test_profile_overrides_and_selection(tmp_path):
    raw = yaml.safe_load(EXAMPLE.read_text())
    raw["profiles_dir"] = str(tmp_path / "no_user_folders")  # hermetic: ignore whatever users exist in this checkout
    raw["profiles"] = [{"name": "me"}, {"name": "friend", "search": {"keywords": ["Java Developer"], "min_match_score": 80}}]
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump(raw))
    s = load_settings(p, env={})
    friend = s.get_profile("friend")
    eff = s.effective_search(friend)
    assert eff.keywords == ["Java Developer"] and eff.min_match_score == 80
    assert eff.max_applications_per_day == s.search.max_applications_per_day  # inherited
    assert [x.name for x in s.profiles_to_run(["me,friend"])] == ["me", "friend"]
    assert [x.name for x in s.profiles_to_run(["all"])] == ["me", "friend"]
    assert [x.name for x in s.profiles_to_run(None)] == ["me"]  # no active_profile set -> first enabled user
    assert s.session_dir(friend) != s.session_dir(s.get_profile("me"))  # separate cookie storage
    with pytest.raises(ConfigError):
        s.profiles_to_run(["ghost"])


def _settings_with_user(tmp_path, profile_yaml: str):
    raw = yaml.safe_load(EXAMPLE.read_text())
    d = tmp_path / "profiles" / "pat"
    d.mkdir(parents=True)
    (d / "profile_data.yaml").write_text(profile_yaml)
    raw["profiles_dir"] = str(tmp_path / "profiles")
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump(raw))
    return load_settings(p, env={})


def test_sample_profile_data_loads(tmp_path):
    s = _settings_with_user(tmp_path, "name: Pat\ntotal_experience_years: 6\nskills: [{name: SEO, years: 4}, Copywriting]\n")
    d = s.load_profile_data(s.get_profile("pat"))
    assert d.skill_years("seo") == 4 and d.skill_years("copywriting") is None  # listed, duration unknown
    assert "email" not in d.llm_context() and "email" in d.llm_context(include_contact=True)
    assert d.missing_fields() == ["current_ctc_lpa", "expected_ctc_lpa", "notice_period_days"]


def test_current_job_description_loaded_from_sibling_file(tmp_path):
    from app.config import load_settings
    raw = yaml.safe_load(EXAMPLE.read_text())
    d = tmp_path / "prof"; d.mkdir()
    (d / "profile_data.yaml").write_text("name: T\ntotal_experience_years: 3\ncurrent_ctc_lpa: 1\nexpected_ctc_lpa: 2\n"
                                          "notice_period_days: 30\nlocation: X\n")
    (d / "current_job_description.txt").write_text("Built things.\n")
    raw["profiles"] = [{"name": "me", "profile_data_path": str(d / "profile_data.yaml")}]
    p = tmp_path / "c.yaml"; p.write_text(yaml.safe_dump(raw))
    s = load_settings(p, env={})
    assert s.load_profile_data(s.get_profile("me")).current_job_description == "Built things."


def test_example_config_is_neutral_for_any_profession():
    """The shipped defaults must not assume a profession, a city, a salary scale or particular companies."""
    s = load_settings(EXAMPLE, env={})
    assert s.search.keywords == [] and s.search.locations == [] and s.search.salary_min_lpa is None
    assert s.search.company_blacklist == [] and s.search.company_whitelist == [] and s.search.exclude_keywords == []
    assert s.search.experience_min is None and s.search.experience_max is None
    assert s.onboarding.search_locations == [] and s.search.external_exclude_companies == []
    assert s.search.max_applications_per_day == 15 and s.search.max_applications_per_run == 5  # conservative for new accounts
    assert s.search.use_nvites and s.search.use_early_access and s.search.apply_on_company_site
    assert s.search.early_access_share_all is False  # relevance-filtered unless a user opts in
    assert s.search.freshness_ladder_days == [1, 3, 7]
    assert s.profile_update.actions.reupload_resume and s.profile_update.actions.complete_profile
    assert s.schedule.job_cycle_interval_minutes == 45 and s.context_file == "CONTEXT.md"


def test_legacy_dry_run_and_approved_keys_are_accepted_and_ignored(tmp_path):
    """Old config files / env vars / overrides.yaml that still say dry_run or approved must not break loading."""
    raw = yaml.safe_load(EXAMPLE.read_text())
    folder = tmp_path / "profiles" / "pat"
    folder.mkdir(parents=True)
    (folder / "profile_data.yaml").write_text("name: Pat\ntotal_experience_years: 3\n")
    (folder / "overrides.yaml").write_text("approved: false\nsearch:\n  dry_run: true\n  keywords: [Analyst]\n")
    raw["profiles_dir"] = str(tmp_path / "profiles")
    raw["search"]["dry_run"] = True
    p = tmp_path / "c.yaml"
    p.write_text(yaml.safe_dump(raw))
    s = load_settings(p, env={"NA_SEARCH__DRY_RUN": "true"})
    eff = s.effective_search(s.get_profile("pat"))
    assert eff.keywords == ["Analyst"] and not hasattr(eff, "dry_run") and not hasattr(s.get_profile("pat"), "approved")
