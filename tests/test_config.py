"""Tests for config.py."""
import os
from sitrep.config import Config


def test_config_defaults():
    c = Config()
    assert c.bind_port == 18447
    assert c.daily_token_budget == 1_500_000
    assert c.x_daily_post_cap == 600
    assert c.version == "0.1.0"
    assert c.disable_network_tasks is False
    assert c.db_path == c.data_dir / "sitrep.db"


def test_config_from_env(monkeypatch):
    monkeypatch.setenv("SITREP_PORT", "9999")
    monkeypatch.setenv("SITREP_DISABLE_NETWORK_TASKS", "1")
    monkeypatch.setenv("ZAI_API_KEY", "testkey")
    monkeypatch.setenv("SITREP_X_DAILY_POST_CAP", "100")
    c = Config.from_env()
    assert c.bind_port == 9999
    assert c.disable_network_tasks is True
    assert c.llm_api_key == "testkey"
    assert c.x_daily_post_cap == 100


def test_config_llm_key_precedence(monkeypatch):
    monkeypatch.setenv("SITREP_LLM_API_KEY", "specific")
    monkeypatch.setenv("ZAI_API_KEY", "fallback")
    c = Config.from_env()
    assert c.llm_api_key == "specific"
