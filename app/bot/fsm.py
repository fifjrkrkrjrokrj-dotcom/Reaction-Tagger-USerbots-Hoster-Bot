"""FSM storage backends.

Redis is used when ``REDIS_URL`` is configured.  Otherwise the bot uses MongoDB
Atlas (already required by the application), which is a reliable, persistent
state backend and survives restarts/rehosting.  There is no silent fallback to
in-memory state.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Any, Mapping, Optional

from aiogram.fsm.state import State
from aiogram.fsm.storage.base import BaseStorage, StateType, StorageKey
from motor.motor_asyncio import AsyncIOMotorDatabase

from app.config import ConfigError, Settings
from app.constants import COLL_FSM
from app.db.models import utcnow

logger = logging.getLogger(__name__)


def _storage_key(key: StorageKey) -> str:
    return (
        f"{int(key.bot_id)}:{int(key.chat_id)}:{int(key.user_id)}:"
        f"{int(key.thread_id or 0)}:{key.destiny}"
    )


def _state_value(state: StateType) -> Optional[str]:
    return state.state if isinstance(state, State) else state


class MongoFSMStorage(BaseStorage):
    """Persistent FSM state in MongoDB with a TTL index."""

    def __init__(
        self, db: AsyncIOMotorDatabase, *, ttl_seconds: int = 86_400
    ) -> None:
        self._col = db[COLL_FSM]
        self._ttl = max(60, int(ttl_seconds))

    def _expiry(self):
        return utcnow() + timedelta(seconds=self._ttl)

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        now = utcnow()
        await self._col.update_one(
            {"_id": _storage_key(key)},
            {
                "$set": {
                    "state": _state_value(state),
                    "updated_at": now,
                    "expires_at": self._expiry(),
                },
                "$setOnInsert": {"data": {}},
            },
            upsert=True,
        )

    async def get_state(self, key: StorageKey) -> Optional[str]:
        doc = await self._col.find_one({"_id": _storage_key(key)})
        if not doc:
            return None
        expires_at = doc.get("expires_at")
        if expires_at is not None and expires_at < utcnow():
            await self._col.delete_one({"_id": _storage_key(key)})
            return None
        return doc.get("state")

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        if not isinstance(data, dict):
            raise TypeError("FSM data must be a dict")
        await self._col.update_one(
            {"_id": _storage_key(key)},
            {
                "$set": {
                    "data": dict(data),
                    "updated_at": utcnow(),
                    "expires_at": self._expiry(),
                },
                "$setOnInsert": {"state": None},
            },
            upsert=True,
        )

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        doc = await self._col.find_one({"_id": _storage_key(key)})
        if not doc:
            return {}
        expires_at = doc.get("expires_at")
        if expires_at is not None and expires_at < utcnow():
            await self._col.delete_one({"_id": _storage_key(key)})
            return {}
        data = doc.get("data") or {}
        return dict(data) if isinstance(data, dict) else {}

    async def update_data(
        self, key: StorageKey, data: Mapping[str, Any]
    ) -> dict[str, Any]:
        current = await self.get_data(key)
        current.update(dict(data))
        await self.set_data(key, current)
        return current

    async def close(self) -> None:  # shared Mongo client is closed by main
        return None


class RedisFSMStorage(BaseStorage):
    """Redis-backed FSM storage (JSON values, automatic expiry)."""

    def __init__(self, url: str, *, ttl_seconds: int = 86_400) -> None:
        try:
            import redis.asyncio as redis_asyncio
        except ImportError as exc:  # pragma: no cover - dependency guard
            raise ConfigError(
                "REDIS_URL is set but the 'redis' package is not installed. "
                "Install it or remove REDIS_URL to use MongoDB FSM storage."
            ) from exc
        self._redis = redis_asyncio.from_url(url, decode_responses=True)
        self._ttl = max(60, int(ttl_seconds))
        self._prefix = "reaction-manager:fsm:"

    def _state_key(self, key: StorageKey) -> str:
        return self._prefix + _storage_key(key) + ":state"

    def _data_key(self, key: StorageKey) -> str:
        return self._prefix + _storage_key(key) + ":data"

    async def set_state(self, key: StorageKey, state: StateType = None) -> None:
        value = _state_value(state)
        if value is None:
            await self._redis.delete(self._state_key(key))
            return
        await self._redis.set(self._state_key(key), value, ex=self._ttl)

    async def get_state(self, key: StorageKey) -> Optional[str]:
        return await self._redis.get(self._state_key(key))

    async def set_data(self, key: StorageKey, data: Mapping[str, Any]) -> None:
        if not isinstance(data, dict):
            raise TypeError("FSM data must be a dict")
        await self._redis.set(
            self._data_key(key),
            json.dumps(dict(data), ensure_ascii=False),
            ex=self._ttl,
        )

    async def get_data(self, key: StorageKey) -> dict[str, Any]:
        raw = await self._redis.get(self._data_key(key))
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    async def update_data(
        self, key: StorageKey, data: Mapping[str, Any]
    ) -> dict[str, Any]:
        current = await self.get_data(key)
        current.update(dict(data))
        await self.set_data(key, current)
        return current

    async def close(self) -> None:
        await self._redis.aclose()


def build_fsm_storage(settings: Settings, db: AsyncIOMotorDatabase) -> BaseStorage:
    if settings.redis_url:
        logger.info("FSM storage: Redis")
        return RedisFSMStorage(settings.redis_url, ttl_seconds=settings.fsm_ttl_seconds)
    logger.info("FSM storage: MongoDB (persistent)")
    return MongoFSMStorage(db, ttl_seconds=settings.fsm_ttl_seconds)
