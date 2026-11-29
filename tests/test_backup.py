"""Backup export / restore tests.

The backup must include encrypted session blobs but never the encryption key.
"""

from __future__ import annotations

import json

import pytest

from app.constants import BACKUP_COLLECTIONS
from app.services.backup import BACKUP_FORMAT, BackupError, BackupService
from tests.fakes import FakeBackupRepos, FakeDatabase


def make_service(db: FakeDatabase) -> BackupService:
    return BackupService(FakeBackupRepos(db), database_name="test_db")


def seed(db: FakeDatabase) -> None:
    db["accounts"].docs = [
        {"_id": "acc_1", "owner_id": 1, "label": "Account 01", "status": "online"},
        {"_id": "acc_2", "owner_id": 2, "label": "Other owner", "status": "online"},
    ]
    db["sessions"].docs = [
        {
            "_id": "acc_1",
            "owner_id": 1,
            "ciphertext": b"v1-secret-ciphertext",
            "fingerprint": "abc123",
        }
    ]


@pytest.mark.asyncio
async def test_export_contains_binary_sessions_but_no_key():
    db = FakeDatabase()
    seed(db)
    service = make_service(db)

    raw = await service.export()
    payload = json.loads(raw.decode("utf-8"))

    assert payload["format"] == BACKUP_FORMAT
    assert payload["version"] == 1
    assert payload["database"] == "test_db"
    assert set(payload["collections"]) == set(BACKUP_COLLECTIONS)
    assert payload["counts"]["accounts"] == 2
    assert payload["counts"]["sessions"] == 1

    session_doc = payload["collections"]["sessions"][0]
    assert "$binary" in session_doc["ciphertext"]
    assert "v1-secret-ciphertext" not in raw.decode("utf-8")
    assert "SESSION_ENCRYPTION_KEY" not in raw.decode("utf-8")


@pytest.mark.asyncio
async def test_restore_is_owner_scoped_and_upserts():
    source = FakeDatabase()
    seed(source)
    raw = await make_service(source).export()

    target = FakeDatabase()
    service = make_service(target)
    counts = await service.restore(raw, owner_id=1)

    assert counts["accounts"] == 1
    assert counts["sessions"] == 1
    assert [doc["_id"] for doc in target["accounts"].docs] == ["acc_1"]
    assert target["sessions"].docs[0]["ciphertext"] == b"v1-secret-ciphertext"
    assert any(entry["action"] == "backup_restored" for entry in service._repos.activity_logs.entries)


@pytest.mark.asyncio
async def test_restore_rejects_invalid_backups():
    service = make_service(FakeDatabase())
    with pytest.raises(BackupError):
        await service.restore(b"", owner_id=1)
    with pytest.raises(BackupError):
        await service.restore(b"not json", owner_id=1)
    with pytest.raises(BackupError):
        await service.restore(b'{"format": "other"}', owner_id=1)
    with pytest.raises(BackupError):
        await service.restore(
            b'{"format": "reaction-manager-backup", "version": 999}',
            owner_id=1,
        )


@pytest.mark.asyncio
async def test_restore_skips_documents_without_ids():
    db = FakeDatabase()
    service = make_service(db)
    raw = json.dumps(
        {
            "format": BACKUP_FORMAT,
            "version": 1,
            "collections": {"accounts": [{"owner_id": 1, "label": "no id"}]},
        }
    ).encode("utf-8")
    counts = await service.restore(raw, owner_id=1)
    assert counts["accounts"] == 0
    assert db["accounts"].docs == []
