"""Regression: with no path/CONFIG_FILE, load_settings must find config/ files (Path('') == Path('.'))."""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from app.config import load_settings
from app.errors import ConfigError

ROOT = Path(__file__).resolve().parents[1]


def test_default_lookup_falls_back_to_example(monkeypatch, tmp_path):
    (tmp_path / "config").mkdir()
    shutil.copy(ROOT / "config" / "config.example.yaml", tmp_path / "config" / "config.example.yaml")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CONFIG_FILE", raising=False)
    assert load_settings(env={}).active_profile == ""  # the shipped example names no person


def test_default_lookup_missing_is_a_clear_error(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ConfigError, match="not found"):
        load_settings(env={})
