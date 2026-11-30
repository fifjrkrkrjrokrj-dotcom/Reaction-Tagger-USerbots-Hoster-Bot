"""Shared fakes for the test-suite.

The fakes implement only the small surface the production code depends on.
They deliberately never store OTPs or passwords in history-like structures.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

from telethon.errors import (
    PasswordHashInvalidError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)

from app.auth.gateway import AuthorizedUser, SentCodeInfo
from app.constants import AccountStatus
from app.db.repositories import DuplicateAccountError


@dataclass
class AuthScenario:
    code: str = "00123"
    code_length: int = 5
    password: str = "correct horse battery staple"
    require_2fa: bool = False
    send_error: Optional[BaseException] = None
    code_error: Optional[BaseException] = None
    password_error: Optional[BaseException] = None
    user_id: int = 700_000_001
    username: str = "tester"
    phone: str = "+919876543210"
    session_string: str = "session-string-for-tests"
    dc_id: int = 2


class FakeLoginGateway:
    def __init__(self, scenario: AuthScenario) -> None:
        self.scenario = scenario
        self.connected = False
        self.disconnected = False
        self.sent_codes: List[str] = []
        self.code_attempts: List[str] = []
        self.password_attempts: List[str] = []
        self.password_verified = False
        self.user = AuthorizedUser(
            user_id=scenario.user_id,
            username=scenario.username,
            first_name="Test",
            last_name="User",
            phone=scenario.phone,
            dc_id=scenario.dc_id,
            session_string=scenario.session_string,
        )

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.disconnected = True

    async def send_code(self, phone: str, *, force_sms: bool = False) -> SentCodeInfo:
        if self.scenario.send_error is not None:
            raise self.scenario.send_error
        self.sent_codes.append(phone)
        return SentCodeInfo(
            phone_code_hash=f"hash-{len(self.sent_codes)}",
            code_length=self.scenario.code_length,
            delivery="SentCodeTypeApp",
        )

    async def sign_in_code(
        self, phone: str, code: str, phone_code_hash: str
    ) -> AuthorizedUser:
        if self.scenario.code_error is not None:
            raise self.scenario.code_error
        self.code_attempts.append(code)
        if code != self.scenario.code:
            raise PhoneCodeInvalidError(request=None)
        if self.scenario.require_2fa and not self.password_verified:
            raise SessionPasswordNeededError(request=None)
        self.password_verified = True
        return self.user

    async def sign_in_password(self, password: str) -> AuthorizedUser:
        if self.scenario.password_error is not None:
            raise self.scenario.password_error
        self.password_attempts.append(password)
        if password != self.scenario.password:
            raise PasswordHashInvalidError(request=None)
        self.password_verified = True
        return self.user


class RecordingRegistrar:
    def __init__(self, *, duplicate: bool = False, fail: bool = False) -> None:
        self.calls: List[Dict[str, Any]] = []
        self.duplicate = duplicate
        self.fail = fail

    async def __call__(self, owner_id, user, phone_masked, method):
        self.calls.append(
            {
                "owner_id": owner_id,
                "user": user,
                "phone_masked": phone_masked,
                "method": method,
            }
        )
        if self.duplicate:
            raise DuplicateAccountError({"_id": "acc_existing", "label": "Account 01"})
        if self.fail:
            raise RuntimeError("database is down")
        return {
            "_id": f"acc_{user.user_id}",
            "owner_id": owner_id,
            "label": f"Account {len(self.calls):02d}",
            "tg_user_id": user.user_id,
            "username": user.username,
            "phone_masked": phone_masked,
            "status": AccountStatus.ONLINE.value,
            "auth_method": method.value,
        }


class RecordingHistory:
    def __init__(self) -> None:
        self.entries: List[Dict[str, Any]] = []

    async def __call__(self, owner_id, **kwargs) -> None:
        self.entries.append({"owner_id": owner_id, **kwargs})

    def values_as_text(self) -> str:
        return repr(self.entries)


class FakeAccountClient:
    def __init__(self, registry: "FakeClientRegistry", session_string: str) -> None:
        self.registry = registry
        self.session_string = session_string
        self.connected = False
        self.disconnected = False

    async def connect(self) -> None:
        error = self.registry.errors.get(self.session_string)
        if error is not None:
            raise error
        self.connected = True

    async def get_me(self) -> AuthorizedUser:
        return self.registry.users[self.session_string]

    def is_connected(self) -> bool:
        return bool(self.connected and not self.disconnected)

    async def disconnect(self) -> None:
        self.disconnected = True


class FakeClientRegistry:
    def __init__(self) -> None:
        self.users: Dict[str, AuthorizedUser] = {}
        self.errors: Dict[str, BaseException] = {}
        self.instances: List[FakeAccountClient] = []

    def factory(self, session_string: str) -> FakeAccountClient:
        client = FakeAccountClient(self, session_string)
        self.instances.append(client)
        return client


class FakeAccountsRepo:
    def __init__(self) -> None:
        self.docs: Dict[str, Dict[str, Any]] = {}

    async def get_by_tg(self, owner_id: int, tg_user_id: int):
        for doc in self.docs.values():
            if int(doc["owner_id"]) == int(owner_id) and int(doc["tg_user_id"]) == int(
                tg_user_id
            ):
                return doc
        return None

    async def next_label(self, owner_id: int) -> str:
        count = sum(1 for doc in self.docs.values() if int(doc["owner_id"]) == int(owner_id))
        return f"Account {count + 1:02d}"

    async def create(self, doc: Dict[str, Any]) -> Dict[str, Any]:
        existing = await self.get_by_tg(doc["owner_id"], doc["tg_user_id"])
        if existing is not None:
            raise DuplicateAccountError(existing)
        self.docs[str(doc["_id"])] = dict(doc)
        return doc

    async def get(self, owner_id: int, account_id: str):
        doc = self.docs.get(str(account_id))
        if doc is not None and int(doc["owner_id"]) == int(owner_id):
            return doc
        return None

    async def get_any(self, account_id: str):
        return self.docs.get(str(account_id))

    async def update(self, account_id: str, fields: Dict[str, Any]) -> None:
        if str(account_id) in self.docs:
            self.docs[str(account_id)].update(fields)

    async def update_status(
        self,
        account_id: str,
        status,
        *,
        last_error: Optional[str] = None,
        connected: bool = False,
    ) -> None:
        doc = self.docs.get(str(account_id))
        if doc is None:
            return
        doc["status"] = status.value if isinstance(status, AccountStatus) else str(status)
        if connected:
            doc["last_error"] = None
        elif last_error is not None:
            doc["last_error"] = last_error

    async def list_enabled(self):
        return [doc for doc in self.docs.values() if doc.get("enabled", True)]

    async def list(self, owner_id: int):
        return [doc for doc in self.docs.values() if int(doc["owner_id"]) == int(owner_id)]

    async def delete(self, owner_id: int, account_id: str) -> bool:
        doc = self.docs.get(str(account_id))
        if doc is not None and int(doc["owner_id"]) == int(owner_id):
            self.docs.pop(str(account_id), None)
            return True
        return False

    async def count_by_status(self, owner_id: int) -> Dict[str, int]:
        counts: Dict[str, int] = {}
        for doc in self.docs.values():
            if int(doc["owner_id"]) == int(owner_id):
                key = str(doc.get("status", "offline"))
                counts[key] = counts.get(key, 0) + 1
        return counts


class FakeSessionsRepo:
    def __init__(self) -> None:
        self.docs: Dict[str, Dict[str, Any]] = {}

    async def save(
        self,
        owner_id: int,
        account_id: str,
        ciphertext: bytes,
        *,
        fingerprint: str,
        dc_id: Optional[int] = None,
    ) -> None:
        self.docs[str(account_id)] = {
            "_id": str(account_id),
            "owner_id": int(owner_id),
            "ciphertext": bytes(ciphertext),
            "fingerprint": fingerprint,
            "dc_id": dc_id,
        }

    async def get(self, owner_id: int, account_id: str):
        doc = self.docs.get(str(account_id))
        if doc is not None and int(doc["owner_id"]) == int(owner_id):
            return doc
        return None

    async def delete(self, owner_id: int, account_id: str) -> bool:
        doc = self.docs.get(str(account_id))
        if doc is not None and int(doc["owner_id"]) == int(owner_id):
            self.docs.pop(str(account_id), None)
            return True
        return False


class FakeActivityLogs:
    def __init__(self) -> None:
        self.entries: List[Dict[str, Any]] = []

    async def log(self, owner_id, action, detail="", meta=None) -> None:
        self.entries.append(
            {
                "owner_id": owner_id,
                "action": action,
                "detail": detail,
                "meta": meta or {},
            }
        )


class FakeAssignments:
    def __init__(self) -> None:
        self.removed: List[str] = []

    async def remove_for_account(self, account_id: str) -> int:
        self.removed.append(account_id)
        return 0

    async def groups_for_account(self, owner_id: int, account_id: str):
        return []


class FakeRepos:
    def __init__(self) -> None:
        self.accounts = FakeAccountsRepo()
        self.sessions = FakeSessionsRepo()
        self.activity_logs = FakeActivityLogs()
        self.assignments = FakeAssignments()


class FakeCursor:
    def __init__(self, docs: List[Dict[str, Any]]) -> None:
        self._docs = [dict(doc) for doc in docs]
        self._iterator = iter(self._docs)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._iterator)
        except StopIteration:
            raise StopAsyncIteration


class FakeCollection:
    def __init__(self, docs: Optional[List[Dict[str, Any]]] = None) -> None:
        self.docs: List[Dict[str, Any]] = [dict(doc) for doc in (docs or [])]

    def find(self, query: Dict[str, Any]) -> FakeCursor:
        if not query:
            return FakeCursor(self.docs)
        return FakeCursor(
            [
                doc
                for doc in self.docs
                if all(doc.get(key) == value for key, value in query.items())
            ]
        )

    async def replace_one(self, query: Dict[str, Any], doc: Dict[str, Any], upsert=False):
        for index, existing in enumerate(self.docs):
            if existing.get("_id") == query.get("_id"):
                self.docs[index] = dict(doc)
                return SimpleNamespace(upserted_id=None)
        if upsert:
            self.docs.append(dict(doc))
            return SimpleNamespace(upserted_id=doc.get("_id"))
        return SimpleNamespace(upserted_id=None)


class FakeDatabase:
    def __init__(self) -> None:
        self.collections: Dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection())


class FakeBackupRepos:
    def __init__(self, db: FakeDatabase) -> None:
        self.db = db
        self.activity_logs = FakeActivityLogs()


class FakeMongoCollection:
    """Tiny in-memory subset of the Motor collection used by FSM storage."""

    def __init__(self) -> None:
        self.docs: Dict[str, Dict[str, Any]] = {}

    async def update_one(self, query, update, upsert=False):
        key = query["_id"]
        doc = self.docs.get(key)
        if doc is None:
            if not upsert:
                return
            doc = {"_id": key}
        for field, value in update.get("$setOnInsert", {}).items():
            doc.setdefault(field, value)
        for field, value in update.get("$set", {}).items():
            doc[field] = value
        self.docs[key] = doc

    async def find_one(self, query):
        return self.docs.get(query["_id"])

    async def delete_one(self, query):
        self.docs.pop(query["_id"], None)


class FakeMongoDatabase:
    def __init__(self) -> None:
        self.collection = FakeMongoCollection()

    def __getitem__(self, name: str) -> FakeMongoCollection:
        return self.collection


def make_user(
    user_id: int = 700_000_001,
    *,
    username: str = "tester",
    phone: str = "+919876543210",
    session_string: Optional[str] = None,
) -> AuthorizedUser:
    return AuthorizedUser(
        user_id=user_id,
        username=username,
        first_name="Test",
        last_name="User",
        phone=phone,
        dc_id=2,
        session_string=session_string or f"session-{user_id}",
    )


def make_valid_string_session() -> str:
    """Create a structurally valid Telethon StringSession for importer tests."""
    from telethon.crypto import AuthKey
    from telethon.sessions import StringSession

    session = StringSession()
    session._dc_id = 2
    session._server_address = "149.154.167.51"
    session._port = 443
    session._auth_key = AuthKey(os.urandom(256))
    return StringSession.save(session)
