"""Group sync tests: importing every chat an account can see."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import pytest

from app.services.groups import GroupError, GroupManager


class FakeDialogClient:
    def __init__(self, dialogs: List[Dict[str, Any]]) -> None:
        self.dialogs = dialogs
        self.calls = 0

    async def iter_chat_dialogs(self, limit: Optional[int] = None):
        self.calls += 1
        return [dict(item) for item in self.dialogs]


class FakeAccountsRepo:
    def __init__(self, accounts: List[Dict[str, Any]]) -> None:
        self._accounts = accounts

    async def list(self, owner_id: int):
        return [dict(a) for a in self._accounts if int(a["owner_id"]) == int(owner_id)]

    async def get(self, owner_id: int, account_id: str):
        for account in self._accounts:
            if str(account["_id"]) == str(account_id) and int(account["owner_id"]) == int(
                owner_id
            ):
                return dict(account)
        return None


class FakeGroupsRepo:
    def __init__(self) -> None:
        self.docs: Dict[str, Dict[str, Any]] = {}
        self._seq = 0

    async def get_by_chat(self, owner_id: int, chat_id: int):
        for doc in self.docs.values():
            if int(doc["owner_id"]) == int(owner_id) and int(doc["chat_id"]) == int(
                chat_id
            ):
                return doc
        return None

    async def upsert(
        self,
        owner_id: int,
        chat_id: int,
        *,
        title: str,
        username=None,
        added_by_account=None,
        peer=None,
    ):
        existing = await self.get_by_chat(owner_id, chat_id)
        if existing is not None:
            existing.update({"title": title, "username": username, "peer": peer})
            return existing
        self._seq += 1
        doc = {
            "_id": f"g{self._seq}",
            "owner_id": int(owner_id),
            "chat_id": int(chat_id),
            "title": title,
            "username": username,
            "added_by_account": added_by_account,
            "peer": peer,
        }
        self.docs[doc["_id"]] = doc
        return doc


class FakeAssignments:
    def __init__(self) -> None:
        self.rows: List[Any] = []

    async def assign(self, owner_id, account_id, group_id):
        self.rows.append((str(account_id), str(group_id)))


class FakeActivityLogs:
    def __init__(self) -> None:
        self.entries: List[Any] = []

    async def log(self, owner_id, action, detail="", meta=None):
        self.entries.append((action, detail, meta))


class FakeRepos:
    def __init__(self, accounts: FakeAccountsRepo) -> None:
        self.accounts = accounts
        self.groups = FakeGroupsRepo()
        self.assignments = FakeAssignments()
        self.activity_logs = FakeActivityLogs()


class FakeAccountManager:
    def __init__(self, runtimes: Dict[str, Any]) -> None:
        self._runtimes = runtimes

    def get_runtime(self, account_id: str):
        return self._runtimes.get(str(account_id))


def build(accounts: FakeAccountsRepo, runtimes: Dict[str, Any]):
    repos = FakeRepos(accounts)
    manager = GroupManager(repos, FakeAccountManager(runtimes))  # type: ignore[arg-type]
    return manager, repos


@pytest.mark.asyncio
async def test_sync_dialogs_imports_every_chat_and_assigns_account() -> None:
    accounts = FakeAccountsRepo([{"_id": "acc_1", "owner_id": 7, "label": "Account 01"}])
    client = FakeDialogClient(
        [
            {
                "chat_id": -100111,
                "title": "Archived Group",
                "username": None,
                "peer": {"type": "channel", "id": 111, "access_hash": 5},
            },
            {
                "chat_id": -100222,
                "title": "Foldered Channel",
                "username": "chan",
                "peer": {"type": "channel", "id": 222, "access_hash": 6},
            },
        ]
    )
    manager, repos = build(accounts, {"acc_1": client})

    result = await manager.sync_dialogs(7, account_id="acc_1")

    assert result == {"discovered": 2, "added": 2, "updated": 0}
    assert len(repos.groups.docs) == 2
    assert repos.assignments.rows == [("acc_1", "g1"), ("acc_1", "g2")]


@pytest.mark.asyncio
async def test_sync_dialogs_updates_existing_group() -> None:
    accounts = FakeAccountsRepo([{"_id": "acc_1", "owner_id": 7, "label": "Account 01"}])
    client = FakeDialogClient(
        [
            {
                "chat_id": -100111,
                "title": "Renamed",
                "username": "renamed",
                "peer": {"type": "channel", "id": 111, "access_hash": 9},
            }
        ]
    )
    manager, repos = build(accounts, {"acc_1": client})

    await manager.sync_dialogs(7, account_id="acc_1")
    result = await manager.sync_dialogs(7, account_id="acc_1")

    assert result == {"discovered": 1, "added": 0, "updated": 1}
    assert len(repos.groups.docs) == 1
    assert repos.groups.docs["g1"]["title"] == "Renamed"


@pytest.mark.asyncio
async def test_sync_all_accounts_scans_only_online_accounts() -> None:
    accounts = FakeAccountsRepo(
        [
            {"_id": "acc_1", "owner_id": 7, "label": "Account 01"},
            {"_id": "acc_2", "owner_id": 7, "label": "Account 02"},
        ]
    )
    online = FakeDialogClient(
        [
            {
                "chat_id": -100111,
                "title": "A",
                "username": None,
                "peer": {"type": "channel", "id": 111, "access_hash": 1},
            }
        ]
    )
    manager, _ = build(accounts, {"acc_1": online})

    totals = await manager.sync_all_accounts(7)

    assert totals == {"accounts": 1, "discovered": 1, "added": 1, "updated": 0}
    assert online.calls == 1


@pytest.mark.asyncio
async def test_sync_dialogs_raises_when_account_offline() -> None:
    accounts = FakeAccountsRepo([{"_id": "acc_1", "owner_id": 7, "label": "Account 01"}])
    manager, _ = build(accounts, {})

    with pytest.raises(GroupError):
        await manager.sync_dialogs(7, account_id="acc_1")
