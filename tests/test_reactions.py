"""Reaction engine tests for throttling, distinct users and Saved Messages logs."""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

import pytest
from telethon.errors import FloodWaitError

from app.services.reactions import ReactionEngine, ReactionManager, message_link


class FakeAccountClient:
    def __init__(self) -> None:
        self.reactions: List[Dict[str, Any]] = []
        self.saved: List[str] = []
        self.error: Optional[BaseException] = None

    async def send_reaction(
        self, peer: Any, chat_id: int, message_id: int, emoji: str
    ) -> None:
        if self.error is not None:
            raise self.error
        self.reactions.append(
            {
                "peer": peer,
                "chat_id": chat_id,
                "message_id": message_id,
                "emoji": emoji,
            }
        )

    async def log_to_saved(self, text: str) -> None:
        self.saved.append(text)


class FakeAccounts:
    def __init__(self, client: FakeAccountClient) -> None:
        self.client = client
        self.doc = {
            "_id": "acc_1",
            "owner_id": 7,
            "enabled": True,
            "tg_user_id": 100,
        }

    async def get_any(self, account_id: str):
        return self.doc if account_id == "acc_1" else None

    def get_runtime(self, account_id: str):
        return self.client if account_id == "acc_1" else None


class FakeReactionSettings:
    async def get(self, owner_id: int, group_id: str):
        return None


class FakeReactionHistory:
    def __init__(self) -> None:
        self.records: List[Dict[str, Any]] = []

    async def record(self, owner_id: int, **kwargs: Any) -> None:
        self.records.append({"owner_id": owner_id, **kwargs})


class FakeActivityLogs:
    async def log(self, owner_id, action, detail="", meta=None) -> None:
        pass


class FakeRepos:
    def __init__(self) -> None:
        self.accounts = FakeAccounts(FakeAccountClient())
        self.reaction_settings = FakeReactionSettings()
        self.reaction_history = FakeReactionHistory()
        self.activity_logs = FakeActivityLogs()


def build_manager() -> tuple[ReactionManager, FakeRepos]:
    repos = FakeRepos()
    manager = ReactionManager(repos, repos.accounts)  # type: ignore[arg-type]
    # Disable throttling for deterministic tests.
    manager._min_interval = 0.0
    manager._max_interval = 0.0
    return manager, repos


def test_message_link_public_and_private() -> None:
    assert message_link(-1001234567890, 42) == "https://t.me/c/1234567890/42"
    assert message_link(-123456789, 42) == "https://t.me/c/123456789/42"
    assert message_link(123456789, 42) == "https://t.me/c/123456789/42"
    assert message_link(-1001234567890, 42, "MyGroup") == "https://t.me/MyGroup/42"
    assert message_link(-1001234567890, 42, "@MyGroup") == "https://t.me/MyGroup/42"


@pytest.mark.asyncio
async def test_reaction_is_logged_to_saved_messages() -> None:
    manager, repos = build_manager()
    client = repos.accounts.client

    ok = await manager.handle_message(
        "acc_1",
        -1001234567890,
        42,
        None,
        555,
        "loggroup",
        "Log Group",
    )

    assert ok is True
    assert len(client.reactions) == 1
    assert client.reactions[0]["message_id"] == 42
    assert len(client.saved) == 1
    assert "https://t.me/loggroup/42" in client.saved[0]
    assert "Log Group" in client.saved[0]

    await asyncio.sleep(0)
    assert repos.reaction_history.records[0]["status"] == "sent"


@pytest.mark.asyncio
async def test_same_sender_is_skipped_in_one_cycle() -> None:
    manager, repos = build_manager()
    client = repos.accounts.client

    first = await manager.handle_message(
        "acc_1", -1001234567890, 1, None, 555, "loggroup", "Log Group"
    )
    second = await manager.handle_message(
        "acc_1", -1001234567890, 2, None, 555, "loggroup", "Log Group"
    )

    assert first is True
    assert second is False
    assert len(client.reactions) == 1


class FakeTelegramClient:
    def __init__(self) -> None:
        self.handlers: List[Any] = []

    def add_event_handler(self, handler: Any, event: Any) -> None:
        self.handlers.append(handler)

    def remove_event_handler(self, handler: Any) -> None:
        if handler in self.handlers:
            self.handlers.remove(handler)


class FakeRuntime:
    def __init__(self) -> None:
        self.client = FakeTelegramClient()


class FakeEngineAccounts:
    def __init__(self) -> None:
        self._runtimes: Dict[str, FakeRuntime] = {}
        self.docs: Dict[str, Dict[str, Any]] = {}

    def runtimes(self) -> Dict[str, FakeRuntime]:
        return dict(self._runtimes)

    def get_runtime(self, account_id: str):
        return self._runtimes.get(account_id)

    async def get_account_by_id(self, account_id: str):
        return self.docs.get(account_id)


class FakeReactionManager:
    async def handle_message(self, *args: Any, **kwargs: Any) -> bool:
        return True


@pytest.mark.asyncio
async def test_engine_re_registers_handler_after_reconnect() -> None:
    accounts = FakeEngineAccounts()
    engine = ReactionEngine(FakeReactionManager(), accounts)  # type: ignore[arg-type]
    accounts.docs["acc_1"] = {"_id": "acc_1", "enabled": True}
    old_runtime = FakeRuntime()
    accounts._runtimes["acc_1"] = old_runtime

    await engine.refresh()
    assert len(old_runtime.client.handlers) == 1

    new_runtime = FakeRuntime()
    accounts._runtimes["acc_1"] = new_runtime
    await engine.refresh()

    assert old_runtime.client.handlers == []
    assert len(new_runtime.client.handlers) == 1


@pytest.mark.asyncio
async def test_flood_wait_sets_cooldown_and_does_not_hammer() -> None:
    manager, repos = build_manager()
    client = repos.accounts.client
    client.error = FloodWaitError(request=None, capture=120)

    first = await manager.handle_message(
        "acc_1", -1001234567890, 1, None, 555, "loggroup", "Log Group"
    )

    assert first is False
    assert manager._cooldown_until["acc_1"] > time.monotonic()
    client.error = None

    second = await manager.handle_message(
        "acc_1", -1001234567890, 2, None, 777, "loggroup", "Log Group"
    )

    assert second is False
    assert len(client.reactions) == 0
