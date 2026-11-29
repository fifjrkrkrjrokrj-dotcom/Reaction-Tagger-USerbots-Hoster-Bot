"""Configuration validation tests."""

from __future__ import annotations

import pytest

from app.config import ConfigError, Settings


def set_required(monkeypatch, **overrides):
    values = {
        "BOT_TOKEN": "123456:abcdefghijklmnopqrstuvwxyz",
        "OWNER_ID": "123456789",
        "API_ID": "123456",
        "API_HASH": "0123456789abcdef0123456789abcdef",
        "MONGO_URL": "mongodb+srv://user:pass@cluster.mongodb.net/?retryWrites=true",
        "SESSION_ENCRYPTION_KEY": "a" * 32,
    }
    values.update(overrides)
    for name, value in values.items():
        monkeypatch.setenv(name, value)


def clear(monkeypatch):
    for name in (
        "BOT_TOKEN",
        "OWNER_ID",
        "API_ID",
        "API_HASH",
        "MONGO_URL",
        "SESSION_ENCRYPTION_KEY",
        "DATABASE_NAME",
        "REDIS_URL",
        "MAX_ZIP_BYTES",
        "AUTO_CONNECT_ON_START",
    ):
        monkeypatch.delenv(name, raising=False)


def test_valid_settings(monkeypatch):
    clear(monkeypatch)
    set_required(monkeypatch)
    settings = Settings.from_env(load_file=False)
    assert settings.owner_id == 123456789
    assert settings.api_id == 123456
    assert settings.database_name == "telegram_reaction_manager"
    assert settings.mongo_provider == "MongoDB Atlas"
    assert settings.mongo_host == "cluster.mongodb.net"
    assert settings.redis_url is None
    assert settings.max_zip_bytes == 20 * 1024 * 1024


def test_missing_required_values(monkeypatch):
    clear(monkeypatch)
    with pytest.raises(ConfigError):
        Settings.from_env(load_file=False)


def test_placeholder_is_rejected(monkeypatch):
    clear(monkeypatch)
    set_required(monkeypatch, BOT_TOKEN="your_bot_token_here")
    with pytest.raises(ConfigError):
        Settings.from_env(load_file=False)


def test_missing_owner_is_rejected(monkeypatch):
    clear(monkeypatch)
    set_required(monkeypatch)
    monkeypatch.delenv("OWNER_ID")
    with pytest.raises(ConfigError):
        Settings.from_env(load_file=False)


def test_missing_api_id_is_rejected(monkeypatch):
    clear(monkeypatch)
    set_required(monkeypatch)
    monkeypatch.delenv("API_ID")
    with pytest.raises(ConfigError):
        Settings.from_env(load_file=False)


def test_bad_mongo_url(monkeypatch):
    clear(monkeypatch)
    set_required(monkeypatch, MONGO_URL="postgres://localhost/db")
    with pytest.raises(ConfigError):
        Settings.from_env(load_file=False)


def test_short_encryption_key(monkeypatch):
    clear(monkeypatch)
    set_required(monkeypatch, SESSION_ENCRYPTION_KEY="short")
    with pytest.raises(ConfigError):
        Settings.from_env(load_file=False)


def test_bad_database_name(monkeypatch):
    clear(monkeypatch)
    set_required(monkeypatch, DATABASE_NAME="../evil")
    with pytest.raises(ConfigError):
        Settings.from_env(load_file=False)


def test_redis_url_optional(monkeypatch):
    clear(monkeypatch)
    set_required(monkeypatch, REDIS_URL="redis://localhost:6379/0")
    settings = Settings.from_env(load_file=False)
    assert settings.redis_url == "redis://localhost:6379/0"
