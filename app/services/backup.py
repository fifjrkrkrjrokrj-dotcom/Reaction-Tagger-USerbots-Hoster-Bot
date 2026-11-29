"""Encrypted-session-safe backup and restore.

A backup contains every important collection, including ciphertext session
blobs, but never the encryption key.  Without ``SESSION_ENCRYPTION_KEY`` the
restored sessions are intentionally undecryptable.  Keep the key in your
password manager, separately from the backup file.
"""

from __future__ import annotations

import base64
import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.constants import BACKUP_COLLECTIONS, COLL_BOT_SETTINGS
from app.db.models import iso_now
from app.db.repositories import Repositories

logger = logging.getLogger(__name__)

BACKUP_FORMAT = "reaction-manager-backup"
BACKUP_VERSION = 1
_MAX_RESTORE_BYTES = 50 * 1024 * 1024


class BackupError(RuntimeError):
    pass


def _encode(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"$binary": base64.b64encode(value).decode("ascii")}
    if isinstance(value, bytearray):
        return {"$binary": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _encode(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encode(item) for item in value]
    return value


def _decode(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value.keys()) == {"$binary"}:
            try:
                return base64.b64decode(str(value["$binary"]))
            except Exception as exc:  # noqa: BLE001
                raise BackupError("Backup contains an invalid binary value") from exc
        return {str(key): _decode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode(item) for item in value]
    return value


class BackupService:
    def __init__(self, repos: Repositories, *, database_name: str) -> None:
        self._repos = repos
        self._database_name = database_name

    async def export(self) -> bytes:
        payload: Dict[str, Any] = {
            "format": BACKUP_FORMAT,
            "version": BACKUP_VERSION,
            "created_at": iso_now(),
            "database": self._database_name,
            "collections": {},
            "counts": {},
        }
        for name in BACKUP_COLLECTIONS:
            cursor = self._repos.db[name].find({})
            docs = [doc async for doc in cursor]
            # Never export the auto-generated encryption key, even though it is
            # stored in bot_settings.  Backups remain non-secret by default.
            if name == COLL_BOT_SETTINGS:
                docs = [
                    doc for doc in docs
                    if doc.get("_id") != "session_encryption_key"
                ]
            payload["collections"][name] = [_encode(doc) for doc in docs]
            payload["counts"][name] = len(docs)
        data = json.dumps(
            payload, ensure_ascii=False, indent=2, sort_keys=True
        ).encode("utf-8")
        await self._log("backup_created", f"{len(data)} bytes")
        logger.info("database backup created (%s bytes)", len(data))
        return data

    async def restore(self, raw: bytes, *, owner_id: int) -> Dict[str, int]:
        if not raw:
            raise BackupError("The backup file is empty.")
        if len(raw) > _MAX_RESTORE_BYTES:
            raise BackupError("The backup file is too large.")
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BackupError("The backup file is not valid JSON.") from exc
        if not isinstance(payload, dict) or payload.get("format") != BACKUP_FORMAT:
            raise BackupError("This is not a Reaction Manager backup file.")
        if int(payload.get("version", 0)) > BACKUP_VERSION:
            raise BackupError("This backup was created by a newer version.")

        collections = payload.get("collections")
        if not isinstance(collections, dict):
            raise BackupError("The backup has no collections section.")

        restored: Dict[str, int] = {}
        for name in BACKUP_COLLECTIONS:
            docs = collections.get(name, [])
            if not isinstance(docs, list):
                continue
            count = 0
            for raw_doc in docs:
                if not isinstance(raw_doc, dict):
                    continue
                doc = _decode(raw_doc)
                doc_id = doc.get("_id")
                if not isinstance(doc_id, (str, int)):
                    continue
                # Never overwrite the target's encryption key with a restored one.
                if name == COLL_BOT_SETTINGS and doc_id == "session_encryption_key":
                    continue
                if "owner_id" in doc:
                    try:
                        doc_owner = int(doc["owner_id"])
                    except (TypeError, ValueError):
                        logger.warning("skipping %s document with invalid owner_id", name)
                        continue
                    if doc_owner != int(owner_id):
                        # Never let a backup from another owner overwrite this one.
                        continue
                try:
                    await self._repos.db[name].replace_one(
                        {"_id": doc_id}, doc, upsert=True
                    )
                    count += 1
                except Exception as exc:  # noqa: BLE001 - keep restoring the rest
                    logger.warning(
                        "could not restore %s document: %s", name, type(exc).__name__
                    )
            restored[name] = count

        await self._log(
            "backup_restored",
            ", ".join(f"{name}={count}" for name, count in restored.items()),
        )
        logger.info("database restore completed: %s", restored)
        return restored

    async def summary(self) -> Dict[str, int]:
        return await self._repos.db.command("dbStats")  # type: ignore[return-value]

    async def _log(self, action: str, detail: str) -> None:
        try:
            await self._repos.activity_logs.log(0, action, detail)
        except Exception as exc:  # noqa: BLE001
            logger.error("activity log write failed: %s", type(exc).__name__)
