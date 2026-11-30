"""Central Account Manager tests with encrypted-session persistence."""

from __future__ import annotations

import base64
import os

import pytest

from app.accounts.manager import AccountError, AccountManager
from app.constants import AccountStatus, AuthMethod
from app.core.crypto import SessionCipher
from app.db.repositories import DuplicateAccountError
from app.sessions.store import SessionStore
from tests.fakes import FakeClientRegistry, FakeRepos, make_user


def build_manager(repos=None, registry=None, cipher=None):
    repos = repos or FakeRepos()
    registry = registry or FakeClientRegistry()
    cipher = cipher or SessionCipher(
        base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    )
    store = SessionStore(cipher, repos.sessions)
    manager = AccountManager(repos, store, registry.factory)
    return manager, repos, registry


@pytest.mark.asyncio
async def test_add_account_encrypts_session_and_connects():
    manager, repos, registry = build_manager()
    registry.users["session-1"] = make_user(1, session_string="session-1")

    doc = await manager.add_from_session_string(
        10, "session-1", AuthMethod.SESSION, source="upload.session"
    )

    assert doc["status"] == AccountStatus.ONLINE.value
    assert doc["auth_method"] == AuthMethod.SESSION.value
    assert doc["tg_user_id"] == 1
    assert doc["label"] == "Account 01"
    assert manager.get_runtime(doc["_id"]) is not None

    stored = repos.sessions.docs[doc["_id"]]
    assert b"session-1" not in stored["ciphertext"]
    assert stored["fingerprint"]
    assert any(entry["action"] == "account_added" for entry in repos.activity_logs.entries)


@pytest.mark.asyncio
async def test_duplicate_account_is_rejected():
    manager, repos, registry = build_manager()
    registry.users["session-1"] = make_user(1, session_string="session-1")

    await manager.add_from_session_string(10, "session-1", AuthMethod.SESSION)
    with pytest.raises(DuplicateAccountError):
        await manager.add_from_session_string(10, "session-1", AuthMethod.SESSION)

    assert len(repos.accounts.docs) == 1


@pytest.mark.asyncio
async def test_accounts_survive_restart():
    cipher = SessionCipher(base64.urlsafe_b64encode(os.urandom(32)).decode("ascii"))
    manager, repos, registry = build_manager(cipher=cipher)
    registry.users["session-1"] = make_user(1, session_string="session-1")
    doc = await manager.add_from_session_string(10, "session-1", AuthMethod.SESSION)
    await manager.disconnect_all()

    # A restart uses the same SESSION_ENCRYPTION_KEY from the environment.
    restarted, _, _ = build_manager(repos, registry, cipher=cipher)
    result = await restarted.connect_all()
    assert result == {"total": 1, "online": 1, "failed": 0}
    assert restarted.get_runtime(doc["_id"]) is not None
    assert repos.accounts.docs[doc["_id"]]["status"] == AccountStatus.ONLINE.value


@pytest.mark.asyncio
async def test_connect_all_only_disconnected_skips_healthy_accounts():
    manager, repos, registry = build_manager()
    registry.users["session-1"] = make_user(1, session_string="session-1")
    registry.users["session-2"] = make_user(2, session_string="session-2")
    first = await manager.add_from_session_string(10, "session-1", AuthMethod.SESSION)
    await manager.add_from_session_string(10, "session-2", AuthMethod.SESSION)

    await manager.get_runtime(first["_id"]).disconnect()
    assert manager.online_count() == 1

    result = await manager.connect_all(only_disconnected=True)

    assert result == {"total": 1, "online": 1, "failed": 0}
    assert manager.online_count() == 2


@pytest.mark.asyncio
async def test_corrupt_session_sets_session_error():
    manager, repos, registry = build_manager()
    registry.users["session-1"] = make_user(1, session_string="session-1")
    doc = await manager.add_from_session_string(10, "session-1", AuthMethod.SESSION)

    repos.sessions.docs[doc["_id"]]["ciphertext"] = b"v1" + b"broken"
    assert await manager.connect_account(doc) is False
    assert repos.accounts.docs[doc["_id"]]["status"] == AccountStatus.SESSION_ERROR.value
    assert manager.get_runtime(doc["_id"]) is None


@pytest.mark.asyncio
async def test_session_mismatch_sets_session_error():
    manager, repos, registry = build_manager()
    registry.users["session-1"] = make_user(1, session_string="session-1")
    doc = await manager.add_from_session_string(10, "session-1", AuthMethod.SESSION)

    registry.users["session-1"] = make_user(999, session_string="session-1")
    assert await manager.connect_account(doc) is False
    assert repos.accounts.docs[doc["_id"]]["status"] == AccountStatus.SESSION_ERROR.value
    assert manager.get_runtime(doc["_id"]) is None


@pytest.mark.asyncio
async def test_invalid_session_is_rejected_without_storing():
    manager, repos, registry = build_manager()
    registry.errors["bad-session"] = ConnectionError("offline")

    with pytest.raises(AccountError):
        await manager.add_from_session_string(10, "bad-session", AuthMethod.SESSION)
    assert repos.accounts.docs == {}
    assert repos.sessions.docs == {}


@pytest.mark.asyncio
async def test_delete_account_removes_session_and_assignments():
    manager, repos, registry = build_manager()
    registry.users["session-1"] = make_user(1, session_string="session-1")
    doc = await manager.add_from_session_string(10, "session-1", AuthMethod.SESSION)

    assert await manager.delete_account(10, doc["_id"]) is True
    assert doc["_id"] not in repos.accounts.docs
    assert doc["_id"] not in repos.sessions.docs
    assert doc["_id"] in repos.assignments.removed
    assert manager.get_runtime(doc["_id"]) is None
