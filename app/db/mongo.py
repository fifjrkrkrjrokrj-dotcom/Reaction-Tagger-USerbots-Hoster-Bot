"""MongoDB Atlas connection management.

The application treats MongoDB as the single source of truth.  If the database
is unreachable at startup the process fails loudly instead of falling back to an
empty local store.  While running, health checks and Motor's own connection pool
handle reconnection transparently.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, Optional

from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo import ASCENDING, DESCENDING
from pymongo.errors import PyMongoError

from app.config import Settings
from app.constants import (
    COLL_ACCOUNTS,
    COLL_ACTIVITY_LOGS,
    COLL_ASSIGNMENTS,
    COLL_BOT_SETTINGS,
    COLL_FSM,
    COLL_GROUPS,
    COLL_LOGIN_HISTORY,
    COLL_REACTION_HISTORY,
    COLL_REACTION_SETTINGS,
    COLL_SESSIONS,
    COLL_USERS,
)
from app.db.models import iso_now

logger = logging.getLogger(__name__)


class DatabaseUnavailable(RuntimeError):
    """MongoDB cannot be reached and no local fallback is allowed."""


class MongoDatabase:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: Optional[AsyncIOMotorClient] = None
        self._db: Optional[AsyncIOMotorDatabase] = None
        self._last_check_at: Optional[str] = None
        self._last_latency_ms: Optional[float] = None
        self._connected = False

    # -- lifecycle ---------------------------------------------------------
    async def connect(self, *, attempts: int = 5) -> None:
        if self._client is not None:
            return

        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            client = AsyncIOMotorClient(
                self._settings.mongo_url,
                appname="reaction-manager",
                maxPoolSize=50,
                minPoolSize=1,
                serverSelectionTimeoutMS=8_000,
                connectTimeoutMS=8_000,
                socketTimeoutMS=20_000,
                retryWrites=True,
                tz_aware=True,
            )
            try:
                started = time.perf_counter()
                await client.admin.command("ping")
                latency = (time.perf_counter() - started) * 1000
                self._client = client
                self._db = client[self._settings.database_name]
                self._connected = True
                self._last_check_at = iso_now()
                self._last_latency_ms = round(latency, 2)
                logger.info(
                    "connected to MongoDB database %s (%s, %.1f ms)",
                    self._settings.database_name,
                    self._settings.mongo_provider,
                    latency,
                )
                return
            except Exception as exc:  # noqa: BLE001 - driver raises many types
                last_error = exc
                client.close()
                if attempt < attempts:
                    delay = min(2 ** attempt, 30)
                    logger.warning(
                        "MongoDB connection attempt %s/%s failed (%s); retrying in %ss",
                        attempt,
                        attempts,
                        type(exc).__name__,
                        delay,
                    )
                    await asyncio.sleep(delay)

        raise DatabaseUnavailable(
            "MongoDB is unavailable. The bot will not start with an empty local "
            "database. Check MONGO_URL, Atlas network access (IP allowlist) and "
            f"credentials. Last error: {type(last_error).__name__}"
        ) from last_error

    async def close(self) -> None:
        self._connected = False
        if self._client is not None:
            self._client.close()
            self._client = None
            self._db = None
            logger.info("MongoDB connection closed")

    @property
    def client(self) -> AsyncIOMotorClient:
        if self._client is None:
            raise DatabaseUnavailable("MongoDB client has not been initialised")
        return self._client

    @property
    def db(self) -> AsyncIOMotorDatabase:
        if self._db is None:
            raise DatabaseUnavailable("MongoDB database has not been initialised")
        return self._db

    # -- health ------------------------------------------------------------
    async def ping(self) -> float:
        started = time.perf_counter()
        await self.client.admin.command("ping")
        latency = (time.perf_counter() - started) * 1000
        self._last_check_at = iso_now()
        self._last_latency_ms = round(latency, 2)
        self._connected = True
        return latency

    async def health(self) -> Dict[str, Any]:
        try:
            latency = await self.ping()
            return {
                "connected": True,
                "latency_ms": round(latency, 2),
                "checked_at": self._last_check_at,
                "provider": self._settings.mongo_provider,
                "database": self._settings.database_name,
                "host": self._settings.mongo_host,
            }
        except Exception as exc:  # noqa: BLE001
            self._connected = False
            self._last_check_at = iso_now()
            return {
                "connected": False,
                "latency_ms": None,
                "checked_at": self._last_check_at,
                "provider": self._settings.mongo_provider,
                "database": self._settings.database_name,
                "host": self._settings.mongo_host,
                "error": type(exc).__name__,
            }

    @property
    def last_check_at(self) -> Optional[str]:
        return self._last_check_at

    @property
    def last_latency_ms(self) -> Optional[float]:
        return self._last_latency_ms

    @property
    def connected(self) -> bool:
        return self._connected

    # -- indexes -----------------------------------------------------------
    async def ensure_indexes(self) -> None:
        """Create every index the application relies on (idempotent)."""
        db = self.db
        try:
            await db[COLL_USERS].create_index("last_seen_at")
            await db[COLL_ACCOUNTS].create_index(
                [("owner_id", ASCENDING), ("tg_user_id", ASCENDING)],
                unique=True,
                name="uniq_owner_tg_account",
            )
            await db[COLL_ACCOUNTS].create_index(
                [("owner_id", ASCENDING), ("created_at", ASCENDING)]
            )
            await db[COLL_ACCOUNTS].create_index("status")

            await db[COLL_SESSIONS].create_index("owner_id")

            await db[COLL_GROUPS].create_index(
                [("owner_id", ASCENDING), ("chat_id", ASCENDING)],
                unique=True,
                name="uniq_owner_group",
            )
            await db[COLL_GROUPS].create_index("owner_id")

            await db[COLL_ASSIGNMENTS].create_index(
                [("account_id", ASCENDING), ("group_id", ASCENDING)],
                unique=True,
                name="uniq_account_group",
            )
            await db[COLL_ASSIGNMENTS].create_index("owner_id")
            await db[COLL_ASSIGNMENTS].create_index("group_id")

            await db[COLL_REACTION_SETTINGS].create_index(
                [("owner_id", ASCENDING), ("group_id", ASCENDING)],
                unique=True,
                name="uniq_owner_reaction_group",
            )

            await db[COLL_REACTION_HISTORY].create_index(
                [("owner_id", ASCENDING), ("created_at", DESCENDING)]
            )
            await db[COLL_REACTION_HISTORY].create_index(
                [("account_id", ASCENDING), ("created_at", DESCENDING)]
            )

            await db[COLL_LOGIN_HISTORY].create_index(
                [("owner_id", ASCENDING), ("created_at", DESCENDING)]
            )
            await db[COLL_LOGIN_HISTORY].create_index("account_id")

            await db[COLL_ACTIVITY_LOGS].create_index(
                [("owner_id", ASCENDING), ("created_at", DESCENDING)]
            )

            # FSM records expire automatically; TTL monitor granularity is ~60s.
            await db[COLL_FSM].create_index(
                "expires_at", expireAfterSeconds=0, name="fsm_ttl"
            )
            logger.info("MongoDB indexes verified")
        except PyMongoError as exc:
            raise DatabaseUnavailable(
                f"Could not create MongoDB indexes: {type(exc).__name__}"
            ) from exc

    async def collection_counts(self) -> Dict[str, int]:
        db = self.db
        names = (
            COLL_USERS,
            COLL_ACCOUNTS,
            COLL_SESSIONS,
            COLL_GROUPS,
            COLL_ASSIGNMENTS,
            COLL_REACTION_SETTINGS,
            COLL_REACTION_HISTORY,
            COLL_LOGIN_HISTORY,
            COLL_BOT_SETTINGS,
            COLL_ACTIVITY_LOGS,
        )
        counts: Dict[str, int] = {}
        for name in names:
            try:
                counts[name] = int(await db[name].count_documents({}))
            except PyMongoError:
                counts[name] = -1
        return counts

    async def server_info(self) -> Dict[str, Any]:
        info: Dict[str, Any] = {
            "database": self._settings.database_name,
            "provider": self._settings.mongo_provider,
            "host": self._settings.mongo_host,
            "checked_at": iso_now(),
        }
        try:
            build = await self.client.admin.command("buildInfo")
            info["version"] = build.get("version")
        except Exception:  # noqa: BLE001 - Atlas may restrict buildInfo
            info["version"] = "unknown"
        try:
            stats = await self.db.command("dbStats")
            info["data_size"] = int(stats.get("dataSize", 0))
            info["storage_size"] = int(stats.get("storageSize", 0))
            info["collections"] = int(stats.get("collections", 0))
        except Exception:  # noqa: BLE001
            pass
        info["counts"] = await self.collection_counts()
        return info
