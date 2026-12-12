"""Typed MongoDB repositories.

Every important piece of application state lives here.  Documents use string
``_id`` values so they can be exported and restored without ObjectId conversion
gymnastics.  No method ever stores a plaintext session string, an OTP or a 2FA
password.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional

from motor.motor_asyncio import AsyncIOMotorDatabase
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.constants import (
    COLL_ACCOUNTS,
    COLL_ACTIVITY_LOGS,
    COLL_ASSIGNMENTS,
    COLL_BOT_SETTINGS,
    COLL_GROUPS,
    COLL_LOGIN_HISTORY,
    COLL_REACTION_HISTORY,
    COLL_REACTION_SETTINGS,
    COLL_SESSIONS,
    COLL_USERS,
    AccountStatus,
    DEFAULT_REACTION_EMOJIS,
)
from app.core.redact import scrub_text, scrub_value
from app.db.models import account_label, iso_now, new_id, utcnow

logger = logging.getLogger(__name__)

_LABEL_RE = re.compile(r"(\d+)\s*$")


class DuplicateAccountError(RuntimeError):
    def __init__(self, existing: Dict[str, Any]) -> None:
        self.existing = existing
        label = existing.get("label") or "an existing account"
        super().__init__(f"This Telegram account is already connected as {label}.")


class UsersRepo:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db[COLL_USERS]

    async def touch(
        self,
        tg_user_id: int,
        *,
        username: Optional[str] = None,
        first_name: Optional[str] = None,
        last_name: Optional[str] = None,
        is_owner: bool = False,
    ) -> None:
        now = iso_now()
        await self._col.update_one(
            {"_id": str(int(tg_user_id))},
            {
                "$set": {
                    "tg_user_id": int(tg_user_id),
                    "username": username,
                    "first_name": first_name,
                    "last_name": last_name,
                    "is_owner": bool(is_owner),
                    "last_seen_at": now,
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )

    async def get(self, tg_user_id: int) -> Optional[Dict[str, Any]]:
        return await self._col.find_one({"_id": str(int(tg_user_id))})

    async def count(self) -> int:
        return int(await self._col.count_documents({}))


class AccountsRepo:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db[COLL_ACCOUNTS]

    async def create(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        try:
            await self._col.insert_one(dict(doc))
        except DuplicateKeyError as exc:
            existing = await self._col.find_one(
                {
                    "owner_id": int(doc["owner_id"]),
                    "tg_user_id": int(doc["tg_user_id"]),
                }
            )
            raise DuplicateAccountError(existing or {}) from exc
        return doc

    async def get(self, owner_id: int, account_id: str) -> Optional[Dict[str, Any]]:
        return await self._col.find_one(
            {"_id": account_id, "owner_id": int(owner_id)}
        )

    async def get_any(self, account_id: str) -> Optional[Dict[str, Any]]:
        return await self._col.find_one({"_id": account_id})

    async def get_by_tg(self, owner_id: int, tg_user_id: int) -> Optional[Dict[str, Any]]:
        return await self._col.find_one(
            {"owner_id": int(owner_id), "tg_user_id": int(tg_user_id)}
        )

    async def list(self, owner_id: int) -> List[Dict[str, Any]]:
        cursor = self._col.find({"owner_id": int(owner_id)}).sort("created_at", 1)
        return [doc async for doc in cursor]

    async def list_all(self) -> List[Dict[str, Any]]:
        cursor = self._col.find({}).sort("created_at", 1)
        return [doc async for doc in cursor]

    async def list_enabled(self) -> List[Dict[str, Any]]:
        cursor = self._col.find({"enabled": True}).sort("created_at", 1)
        return [doc async for doc in cursor]

    async def update(self, account_id: str, fields: Dict[str, Any]) -> None:
        payload = dict(fields)
        payload["updated_at"] = iso_now()
        await self._col.update_one({"_id": account_id}, {"$set": payload})

    async def update_status(
        self,
        account_id: str,
        status: AccountStatus | str,
        *,
        last_error: Optional[str] = None,
        connected: bool = False,
    ) -> None:
        fields: Dict[str, Any] = {
            "status": AccountStatus(status).value,
            "updated_at": iso_now(),
        }
        if connected:
            fields["last_connected_at"] = iso_now()
            fields["last_error"] = None
        elif last_error is not None:
            fields["last_error"] = scrub_text(str(last_error))[:500]
        await self._col.update_one({"_id": account_id}, {"$set": fields})

    async def set_enabled(self, account_id: str, enabled: bool) -> None:
        await self._col.update_one(
            {"_id": account_id},
            {"$set": {"enabled": bool(enabled), "updated_at": iso_now()}},
        )

    async def delete(self, owner_id: int, account_id: str) -> bool:
        result = await self._col.delete_one(
            {"_id": account_id, "owner_id": int(owner_id)}
        )
        return result.deleted_count > 0

    async def next_label(self, owner_id: int) -> str:
        highest = 0
        cursor = self._col.find(
            {"owner_id": int(owner_id)}, {"label": 1}
        )
        async for doc in cursor:
            match = _LABEL_RE.search(str(doc.get("label", "")))
            if match:
                highest = max(highest, int(match.group(1)))
        return account_label(highest + 1)

    async def count(self, owner_id: Optional[int] = None) -> int:
        query = {} if owner_id is None else {"owner_id": int(owner_id)}
        return int(await self._col.count_documents(query))

    async def count_by_status(self, owner_id: int) -> Dict[str, int]:
        pipeline = [
            {"$match": {"owner_id": int(owner_id)}},
            {"$group": {"_id": "$status", "count": {"$sum": 1}}},
        ]
        result: Dict[str, int] = {}
        async for row in self._col.aggregate(pipeline):
            result[str(row["_id"])] = int(row["count"])
        return result


class SessionsRepo:
    """Encrypted Telethon session blobs, one document per account."""

    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db[COLL_SESSIONS]

    async def save(
        self,
        owner_id: int,
        account_id: str,
        ciphertext: bytes,
        *,
        fingerprint: str,
        dc_id: Optional[int] = None,
    ) -> None:
        now = iso_now()
        await self._col.update_one(
            {"_id": account_id},
            {
                "$set": {
                    "owner_id": int(owner_id),
                    "ciphertext": bytes(ciphertext),
                    "fingerprint": fingerprint,
                    "dc_id": dc_id,
                    "updated_at": now,
                },
                "$setOnInsert": {"created_at": now},
            },
            upsert=True,
        )

    async def get(self, owner_id: int, account_id: str) -> Optional[Dict[str, Any]]:
        return await self._col.find_one(
            {"_id": account_id, "owner_id": int(owner_id)}
        )

    async def delete(self, owner_id: int, account_id: str) -> bool:
        result = await self._col.delete_one(
            {"_id": account_id, "owner_id": int(owner_id)}
        )
        return result.deleted_count > 0

    async def count(self) -> int:
        return int(await self._col.count_documents({}))


class GroupsRepo:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db[COLL_GROUPS]

    async def upsert(
        self,
        owner_id: int,
        chat_id: int,
        *,
        title: str,
        username: Optional[str] = None,
        added_by_account: Optional[str] = None,
        peer: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        now = iso_now()
        doc = await self._col.find_one_and_update(
            {"owner_id": int(owner_id), "chat_id": int(chat_id)},
            {
                "$set": {
                    "title": title,
                    "username": username,
                    "peer": peer,
                    "approved": True,
                    "updated_at": now,
                },
                "$setOnInsert": {
                    "_id": new_id("grp"),
                    "owner_id": int(owner_id),
                    "chat_id": int(chat_id),
                    "added_by_account": added_by_account,
                    "created_at": now,
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return doc

    async def get(self, owner_id: int, group_id: str) -> Optional[Dict[str, Any]]:
        return await self._col.find_one(
            {"_id": group_id, "owner_id": int(owner_id)}
        )

    async def get_by_chat(self, owner_id: int, chat_id: int) -> Optional[Dict[str, Any]]:
        return await self._col.find_one(
            {"owner_id": int(owner_id), "chat_id": int(chat_id)}
        )

    async def list(self, owner_id: int) -> List[Dict[str, Any]]:
        cursor = self._col.find({"owner_id": int(owner_id)}).sort("created_at", 1)
        return [doc async for doc in cursor]

    async def list_approved(self, owner_id: int) -> List[Dict[str, Any]]:
        cursor = self._col.find(
            {"owner_id": int(owner_id), "approved": True}
        ).sort("created_at", 1)
        return [doc async for doc in cursor]

    async def delete(self, owner_id: int, group_id: str) -> bool:
        result = await self._col.delete_one(
            {"_id": group_id, "owner_id": int(owner_id)}
        )
        return result.deleted_count > 0

    async def count(self, owner_id: Optional[int] = None) -> int:
        query = {} if owner_id is None else {"owner_id": int(owner_id)}
        return int(await self._col.count_documents(query))


class AssignmentsRepo:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db[COLL_ASSIGNMENTS]
        self._groups = db[COLL_GROUPS]

    async def assign(self, owner_id: int, account_id: str, group_id: str) -> None:
        now = iso_now()
        await self._col.update_one(
            {"account_id": account_id, "group_id": group_id},
            {
                "$set": {"owner_id": int(owner_id), "assigned_at": now},
                "$setOnInsert": {"_id": new_id("asg")},
            },
            upsert=True,
        )

    async def unassign(self, account_id: str, group_id: str) -> bool:
        result = await self._col.delete_one(
            {"account_id": account_id, "group_id": group_id}
        )
        return result.deleted_count > 0

    async def remove_for_account(self, account_id: str) -> int:
        result = await self._col.delete_many({"account_id": account_id})
        return int(result.deleted_count)

    async def remove_for_group(self, group_id: str) -> int:
        result = await self._col.delete_many({"group_id": group_id})
        return int(result.deleted_count)

    async def list_for_account(self, account_id: str) -> List[Dict[str, Any]]:
        cursor = self._col.find({"account_id": account_id})
        return [doc async for doc in cursor]

    async def groups_for_account(
        self, owner_id: int, account_id: str
    ) -> List[Dict[str, Any]]:
        assignments = await self.list_for_account(account_id)
        ids = [doc["group_id"] for doc in assignments]
        if not ids:
            return []
        cursor = self._groups.find(
            {"_id": {"$in": ids}, "owner_id": int(owner_id), "approved": True}
        )
        return [doc async for doc in cursor]

    async def accounts_for_group(self, group_id: str) -> List[str]:
        cursor = self._col.find({"group_id": group_id}, {"account_id": 1})
        return [doc["account_id"] async for doc in cursor]

    async def count(self, owner_id: Optional[int] = None) -> int:
        query = {} if owner_id is None else {"owner_id": int(owner_id)}
        return int(await self._col.count_documents(query))


class ReactionSettingsRepo:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db[COLL_REACTION_SETTINGS]

    async def upsert(
        self,
        owner_id: int,
        group_id: str,
        *,
        emojis: Iterable[str],
        probability: float,
        delay_seconds: float,
        enabled: bool,
    ) -> Dict[str, Any]:
        now = iso_now()
        clean = [str(e).strip() for e in emojis if str(e).strip()][:5]
        if not clean:
            clean = list(DEFAULT_REACTION_EMOJIS)
        doc = await self._col.find_one_and_update(
            {"owner_id": int(owner_id), "group_id": group_id},
            {
                "$set": {
                    "emojis": clean,
                    "probability": max(0.0, min(1.0, float(probability))),
                    "delay_seconds": max(0.0, min(60.0, float(delay_seconds))),
                    "enabled": bool(enabled),
                    "updated_at": now,
                },
                "$setOnInsert": {
                    "_id": new_id("rxn"),
                    "owner_id": int(owner_id),
                    "group_id": group_id,
                    "created_at": now,
                },
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return doc

    async def get(self, owner_id: int, group_id: str) -> Optional[Dict[str, Any]]:
        return await self._col.find_one(
            {"owner_id": int(owner_id), "group_id": group_id}
        )

    async def list(self, owner_id: int) -> List[Dict[str, Any]]:
        cursor = self._col.find({"owner_id": int(owner_id)})
        return [doc async for doc in cursor]

    async def delete_for_group(self, group_id: str) -> None:
        await self._col.delete_one({"group_id": group_id})


class ReactionHistoryRepo:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db[COLL_REACTION_HISTORY]

    async def record(
        self,
        owner_id: int,
        *,
        account_id: Optional[str],
        group_id: Optional[str],
        chat_id: Optional[int],
        message_id: Optional[int],
        emoji: Optional[str],
        status: str,
        error: Optional[str] = None,
    ) -> None:
        await self._col.insert_one(
            {
                "_id": new_id("rh"),
                "owner_id": int(owner_id),
                "account_id": account_id,
                "group_id": group_id,
                "chat_id": chat_id,
                "message_id": message_id,
                "emoji": emoji,
                "status": status,
                "error": scrub_text(error)[:300] if error else None,
                "created_at": iso_now(),
            }
        )

    async def recent(self, owner_id: int, limit: int = 10) -> List[Dict[str, Any]]:
        cursor = (
            self._col.find({"owner_id": int(owner_id)})
            .sort("created_at", -1)
            .limit(max(1, int(limit)))
        )
        return [doc async for doc in cursor]

    async def failure_reasons(self, owner_id: int, limit: int = 6) -> List[Dict[str, Any]]:
        """Group failed reactions by error so the dashboard can explain them."""
        cursor = self._col.aggregate(
            [
                {"$match": {"owner_id": int(owner_id), "status": "failed"}},
                {"$group": {"_id": "$error", "count": {"$sum": 1}}},
                {"$sort": {"count": -1}},
                {"$limit": max(1, int(limit))},
            ]
        )
        return [
            {
                "error": str(doc.get("_id") or "unknown"),
                "count": int(doc.get("count") or 0),
            }
            async for doc in cursor
        ]

    async def stats(self, owner_id: int) -> Dict[str, int]:
        now = utcnow()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        total = int(await self._col.count_documents({"owner_id": int(owner_id)}))
        sent = int(
            await self._col.count_documents(
                {"owner_id": int(owner_id), "status": "sent"}
            )
        )
        failed = int(
            await self._col.count_documents(
                {"owner_id": int(owner_id), "status": "failed"}
            )
        )
        today = int(
            await self._col.count_documents(
                {"owner_id": int(owner_id), "created_at": {"$gte": day_start}}
            )
        )
        return {"total": total, "sent": sent, "failed": failed, "today": today}

    async def count(self) -> int:
        return int(await self._col.count_documents({}))


class LoginHistoryRepo:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db[COLL_LOGIN_HISTORY]

    async def record(
        self,
        owner_id: int,
        *,
        account_id: Optional[str],
        account_label: Optional[str],
        auth_method: str,
        status: str,
        error_code: Optional[str] = None,
        phone_masked: Optional[str] = None,
    ) -> None:
        """Record a login attempt. OTPs and passwords are never accepted here."""
        await self._col.insert_one(
            {
                "_id": new_id("lh"),
                "owner_id": int(owner_id),
                "account_id": account_id,
                "account_label": account_label,
                "auth_method": str(auth_method),
                "status": str(status),
                "error_code": (str(error_code)[:64] if error_code else None),
                "phone_masked": phone_masked,
                "created_at": iso_now(),
            }
        )

    async def recent(self, owner_id: int, limit: int = 10) -> List[Dict[str, Any]]:
        cursor = (
            self._col.find({"owner_id": int(owner_id)})
            .sort("created_at", -1)
            .limit(max(1, int(limit)))
        )
        return [doc async for doc in cursor]

    async def stats(self, owner_id: int) -> Dict[str, Any]:
        success = int(
            await self._col.count_documents(
                {"owner_id": int(owner_id), "status": "success"}
            )
        )
        failed = int(
            await self._col.count_documents(
                {"owner_id": int(owner_id), "status": "failed"}
            )
        )
        last_success = await self._col.find_one(
            {"owner_id": int(owner_id), "status": "success"},
            sort=[("created_at", -1)],
        )
        return {
            "success": success,
            "failed": failed,
            "last_success": last_success.get("created_at") if last_success else None,
        }

    async def count(self) -> int:
        return int(await self._col.count_documents({}))


class BotSettingsRepo:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db[COLL_BOT_SETTINGS]

    async def get(self, key: str, default: Any = None) -> Any:
        doc = await self._col.find_one({"_id": key})
        return doc.get("value", default) if doc else default

    async def set(self, key: str, value: Any) -> None:
        await self._col.update_one(
            {"_id": key},
            {
                "$set": {"value": value, "updated_at": iso_now()},
                "$setOnInsert": {"created_at": iso_now()},
            },
            upsert=True,
        )

    async def all(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        async for doc in self._col.find({}):
            result[str(doc["_id"])] = doc.get("value")
        return result


class ActivityLogsRepo:
    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self._col = db[COLL_ACTIVITY_LOGS]

    async def log(
        self,
        owner_id: int,
        action: str,
        detail: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        await self._col.insert_one(
            {
                "_id": new_id("al"),
                "owner_id": int(owner_id),
                "action": str(action)[:80],
                "detail": scrub_text(str(detail))[:500],
                "meta": scrub_value(meta or {}),
                "created_at": iso_now(),
            }
        )

    async def recent(self, owner_id: int, limit: int = 10) -> List[Dict[str, Any]]:
        cursor = (
            self._col.find({"owner_id": int(owner_id)})
            .sort("created_at", -1)
            .limit(max(1, int(limit)))
        )
        return [doc async for doc in cursor]

    async def count(self) -> int:
        return int(await self._col.count_documents({}))


class Repositories:
    """Container exposing every repository used by the application."""

    def __init__(self, db: AsyncIOMotorDatabase) -> None:
        self.db = db
        self.users = UsersRepo(db)
        self.accounts = AccountsRepo(db)
        self.sessions = SessionsRepo(db)
        self.groups = GroupsRepo(db)
        self.assignments = AssignmentsRepo(db)
        self.reaction_settings = ReactionSettingsRepo(db)
        self.reaction_history = ReactionHistoryRepo(db)
        self.login_history = LoginHistoryRepo(db)
        self.bot_settings = BotSettingsRepo(db)
        self.activity_logs = ActivityLogsRepo(db)
