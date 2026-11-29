"""FSM storage tests (Mongo-compatible in-memory collection)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from aiogram.fsm.storage.base import StorageKey

from app.bot.fsm import MongoFSMStorage
from app.db.models import utcnow
from tests.fakes import FakeMongoDatabase


def make_storage(ttl: int = 60):
    db = FakeMongoDatabase()
    return MongoFSMStorage(db, ttl_seconds=ttl), db


@pytest.mark.asyncio
async def test_state_and_data_roundtrip():
    storage, _ = make_storage()
    key = StorageKey(bot_id=1, chat_id=2, user_id=3)

    await storage.set_state(key, "PhoneFlow:phone")
    assert await storage.get_state(key) == "PhoneFlow:phone"

    await storage.set_data(key, {"login_id": "login_1"})
    assert await storage.get_data(key) == {"login_id": "login_1"}

    merged = await storage.update_data(key, {"attempt": 1})
    assert merged == {"login_id": "login_1", "attempt": 1}
    assert await storage.get_data(key) == merged


@pytest.mark.asyncio
async def test_clear_state_and_data():
    storage, _ = make_storage()
    key = StorageKey(bot_id=1, chat_id=2, user_id=3)
    await storage.set_state(key, "PhoneFlow:otp")
    await storage.set_data(key, {"login_id": "x"})

    await storage.set_state(key, None)
    assert await storage.get_state(key) is None
    await storage.set_data(key, {})
    assert await storage.get_data(key) == {}


@pytest.mark.asyncio
async def test_expired_state_is_dropped():
    storage, db = make_storage(ttl=60)
    key = StorageKey(bot_id=1, chat_id=2, user_id=3)
    await storage.set_state(key, "PhoneFlow:phone")
    await storage.set_data(key, {"login_id": "x"})

    doc = db.collection.docs[next(iter(db.collection.docs))]
    doc["expires_at"] = utcnow() - timedelta(seconds=1)

    assert await storage.get_state(key) is None
    assert await storage.get_data(key) == {}
    assert db.collection.docs == {}


@pytest.mark.asyncio
async def test_storage_key_isolation():
    storage, _ = make_storage()
    first = StorageKey(bot_id=1, chat_id=2, user_id=3)
    second = StorageKey(bot_id=1, chat_id=2, user_id=4)

    await storage.set_state(first, "PhoneFlow:phone")
    assert await storage.get_state(second) is None
