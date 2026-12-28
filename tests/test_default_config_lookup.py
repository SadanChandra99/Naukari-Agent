"""A fresh install has NO config file and NO users; the app must still start, and nothing person-specific is global."""
from __future__ import annotations

import pytest

from app.config import load_settings
from app.errors import ConfigError


def test_no_config_file_starts_empty_with_neutral_defaults(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CONFIG_FILE", raising=False)
    s = load_settings(env={})
    assert s.profiles == [] and s.active_profile == "" and s.config_path == ""
    assert s.schedule.timezone and s.browser.timezone_id == s.schedule.timezone  # detected from the machine, never a hard-coded country
    assert s.search.keywords == [] and s.search.locations == [] and s.search.salary_min_lpa is None


def test_env_config_file_that_does_not_exist_is_ignored_but_an_explicit_path_must_exist(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert load_settings(env={"CONFIG_FILE": str(tmp_path / "nope.yaml")}).profiles == []
    with pytest.raises(ConfigError, match="not found"):
        load_settings(tmp_path / "nope.yaml", env={})


def test_timezone_comes_from_the_machine(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TZ", "America/New_York")
    assert load_settings(env={}).schedule.timezone == "America/New_York"
