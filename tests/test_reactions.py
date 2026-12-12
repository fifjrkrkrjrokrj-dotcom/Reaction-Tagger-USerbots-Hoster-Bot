"""Reaction engine tests for throttling, distinct users and Saved Messages logs."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest
from telethon.errors import (
    ChatWriteForbiddenError,
    FloodWaitError,
    ReactionInvalidError,
)
from telethon.tl import types
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.functions.messages import SendReactionRequest

from app.accounts.client import TelethonAccountClient
from app.services.reactions import (
    ReactionEngine,
    ReactionManager,
    _TokenBucket,
    is_real_user_sender,
    message_link,
)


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


class FakeGroups:
    def __init__(self, doc: Optional[Dict[str, Any]] = None) -> None:
        self.doc = doc

    async def get_by_chat(self, owner_id: int, chat_id: int):
        return self.doc


class FakeReactionSettings:
    def __init__(self, docs: Optional[Dict[str, Dict[str, Any]]] = None) -> None:
        self.docs = docs or {}

    async def get(self, owner_id: int, group_id: str):
        return self.docs.get(str(group_id))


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
        self.groups = FakeGroups()
        self.reaction_settings = FakeReactionSettings()
        self.reaction_history = FakeReactionHistory()
        self.activity_logs = FakeActivityLogs()


def build_manager() -> tuple[ReactionManager, FakeRepos]:
    repos = FakeRepos()
    manager = ReactionManager(repos, repos.accounts)  # type: ignore[arg-type]
    # Practically disable throttling for deterministic tests: a huge bucket
    # whose single token refills within a millisecond.
    manager._bucket_capacity = 1000.0
    manager._bucket_refill_seconds = 0.001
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
    assert manager._buckets["acc_1"].tokens == 0
    client.error = None

    second = await manager.handle_message(
        "acc_1", -1001234567890, 2, None, 777, "loggroup", "Log Group"
    )

    assert second is False
    assert len(client.reactions) == 0


def test_real_user_sender_filter_skips_bots_and_non_users() -> None:
    bot = types.User(id=1, bot=True)
    human = types.User(id=2, bot=False)

    assert is_real_user_sender(bot, 1) is False
    assert is_real_user_sender(human, 2) is True

    # Channels and anonymous admins are not User entities.
    assert is_real_user_sender(SimpleNamespace(bot=False), -100123) is False
    # Without an entity, we cannot tell a bot from a human (both have positive
    # IDs), so skip until get_sender() resolves the User entity.
    assert is_real_user_sender(None, -100123) is False
    assert is_real_user_sender(None, 2) is False
    assert is_real_user_sender(None, None) is False
    assert is_real_user_sender(types.User(id=777000, bot=False), 777000) is False
    assert is_real_user_sender(types.User(id=3, bot=False, deleted=True), 3) is False


@pytest.mark.asyncio
async def test_token_bucket_allows_burst_then_throttles() -> None:
    bucket = _TokenBucket(capacity=2, refill_seconds=60)

    await bucket.acquire()
    await bucket.acquire()
    assert bucket.tokens == 0

    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(bucket.acquire(), timeout=0.02)


@pytest.mark.asyncio
async def test_engine_registers_a_handler_for_every_connected_account() -> None:
    accounts = FakeEngineAccounts()
    for index in range(15):
        account_id = f"acc_{index}"
        accounts.docs[account_id] = {"_id": account_id, "enabled": True}
        accounts._runtimes[account_id] = FakeRuntime()

    engine = ReactionEngine(FakeReactionManager(), accounts)  # type: ignore[arg-type]
    await engine.refresh()

    assert engine.handler_count == 15
    assert all(
        len(runtime.client.handlers) == 1
        for runtime in accounts._runtimes.values()
    )


class RecordingReactionManager:
    def __init__(self) -> None:
        self.calls: List[Any] = []

    async def handle_message(self, *args: Any, **kwargs: Any) -> bool:
        self.calls.append((args, kwargs))
        return True


@pytest.mark.asyncio
async def test_engine_skips_bot_and_channel_messages() -> None:
    accounts = FakeEngineAccounts()
    accounts.docs["acc_1"] = {"_id": "acc_1", "enabled": True}
    runtime = FakeRuntime()
    accounts._runtimes["acc_1"] = runtime
    manager = RecordingReactionManager()
    engine = ReactionEngine(manager, accounts)  # type: ignore[arg-type]
    await engine.refresh()
    handler = runtime.client.handlers[0]

    base = {
        "is_private": False,
        "chat_id": -1001234567890,
        "message": SimpleNamespace(id=1, sender_id=555),
        "chat": None,
        "input_chat": None,
    }

    await handler(SimpleNamespace(**base, sender=types.User(id=555, bot=True)))
    await asyncio.sleep(0)
    assert manager.calls == []

    await handler(SimpleNamespace(**base, sender=SimpleNamespace(bot=False)))
    await asyncio.sleep(0)
    assert manager.calls == []

    await handler(SimpleNamespace(**base, sender=types.User(id=555, bot=False)))
    await asyncio.sleep(0)
    assert len(manager.calls) == 1


@pytest.mark.asyncio
async def test_engine_resolves_sender_via_get_sender_and_caches_bots() -> None:
    accounts = FakeEngineAccounts()
    accounts.docs["acc_1"] = {"_id": "acc_1", "enabled": True}
    runtime = FakeRuntime()
    accounts._runtimes["acc_1"] = runtime
    manager = RecordingReactionManager()
    engine = ReactionEngine(manager, accounts)  # type: ignore[arg-type]
    # Verify refresh accepts account_id from AccountManager._notify_runtime_change.
    await engine.refresh("acc_1")
    handler = runtime.client.handlers[0]

    bot_calls = 0

    async def get_bot_sender():
        nonlocal bot_calls
        bot_calls += 1
        return types.User(id=888, bot=True)

    await handler(
        SimpleNamespace(
            is_private=False,
            chat_id=-1001234567890,
            message=SimpleNamespace(id=1, sender_id=888),
            sender=None,
            sender_id=888,
            chat=None,
            input_chat=None,
            get_sender=get_bot_sender,
        )
    )
    # Second message from the same bot should hit the cache without calling get_sender.
    await handler(
        SimpleNamespace(
            is_private=False,
            chat_id=-1001234567890,
            message=SimpleNamespace(id=2, sender_id=888),
            sender=None,
            sender_id=888,
            chat=None,
            input_chat=None,
            get_sender=get_bot_sender,
        )
    )
    await asyncio.sleep(0)
    assert bot_calls == 1
    assert manager.calls == []

    async def get_human_sender():
        return types.User(id=999, bot=False)

    await handler(
        SimpleNamespace(
            is_private=False,
            chat_id=-1001234567890,
            message=SimpleNamespace(id=3, sender_id=999),
            sender=None,
            sender_id=999,
            chat=None,
            input_chat=None,
            get_sender=get_human_sender,
        )
    )
    await asyncio.sleep(0)
    assert len(manager.calls) == 1


@pytest.mark.asyncio
async def test_saved_log_floodwait_does_not_pause_reactions() -> None:
    manager, repos = build_manager()
    client = repos.accounts.client

    async def fail_saved(text: str) -> None:
        raise FloodWaitError(request=None, capture=300)

    client.log_to_saved = fail_saved  # type: ignore[method-assign]

    ok = await manager.handle_message(
        "acc_1", -1001234567890, 10, None, 555, "loggroup", "Log Group"
    )
    assert ok is True
    assert "acc_1" not in manager._cooldown_until


@pytest.mark.asyncio
async def test_group_peer_is_used_when_event_peer_is_missing() -> None:
    manager, repos = build_manager()
    client = repos.accounts.client
    stored_peer = {"type": "channel", "id": 1234567890, "access_hash": 777}
    repos.groups.doc = {
        "_id": "group_1",
        "chat_id": -1001234567890,
        "peer": stored_peer,
    }

    ok = await manager.handle_message(
        "acc_1", -1001234567890, 9, None, 555, None, None
    )

    assert ok is True
    assert client.reactions[0]["peer"] == stored_peer


@pytest.mark.asyncio
async def test_group_settings_are_read_by_group_document_id() -> None:
    manager, repos = build_manager()
    client = repos.accounts.client
    repos.groups.doc = {"_id": "group_1", "chat_id": -1001234567890, "peer": None}
    repos.reaction_settings.docs["group_1"] = {
        "_id": "set_1",
        "group_id": "group_1",
        "emojis": ["🔥"],
        "probability": 1.0,
        "delay_seconds": 0.0,
        "enabled": False,
    }

    ok = await manager.handle_message(
        "acc_1", -1001234567890, 9, None, 555, None, None
    )

    assert ok is False
    assert client.reactions == []


@pytest.mark.asyncio
async def test_diagnostics_count_sent_and_skipped_reactions() -> None:
    manager, _ = build_manager()

    await manager.handle_message(
        "acc_1", -1001234567890, 1, None, 555, "loggroup", "Log Group"
    )
    # Same sender in the same cycle is skipped.
    await manager.handle_message(
        "acc_1", -1001234567890, 2, None, 555, "loggroup", "Log Group"
    )

    counters = manager.diag.snapshot()["counters"]
    assert counters["sent"] == 1
    assert counters["skip:duplicate_sender"] == 1


@pytest.mark.asyncio
async def test_engine_diagnostics_merges_manager_counters() -> None:
    manager, _ = build_manager()
    accounts = FakeEngineAccounts()
    accounts.docs["acc_1"] = {"_id": "acc_1", "enabled": True}
    runtime = FakeRuntime()
    accounts._runtimes["acc_1"] = runtime

    engine = ReactionEngine(manager, accounts)  # type: ignore[arg-type]
    await engine.refresh()
    handler = runtime.client.handlers[0]

    await handler(
        SimpleNamespace(
            is_private=False,
            chat_id=-1001234567890,
            message=SimpleNamespace(id=1, sender_id=555),
            sender=types.User(id=555, bot=False),
            chat=None,
            input_chat=None,
        )
    )
    # The engine dispatches the reaction as a background task that includes a
    # small jitter sleep, so give it a moment to drain.
    await asyncio.sleep(0.7)

    assert manager.diag.snapshot()["counters"]["sent"] == 1
    diagnostics = engine.diagnostics()
    assert diagnostics["handlers"] == 1
    assert diagnostics["counters"]["seen"] == 1
    assert diagnostics["counters"]["queued"] == 1
    assert diagnostics["counters"]["sent"] == 1


@pytest.mark.asyncio
async def test_second_sender_in_the_same_chat_hits_the_chat_cooldown() -> None:
    manager, repos = build_manager()
    client = repos.accounts.client

    first = await manager.handle_message(
        "acc_1", -1001234567890, 1, None, 555, "loggroup", "Log Group"
    )
    second = await manager.handle_message(
        "acc_1", -1001234567890, 2, None, 777, "loggroup", "Log Group"
    )

    assert first is True
    assert second is False
    assert len(client.reactions) == 1
    assert manager.diag.snapshot()["counters"]["skip:chat_cooldown"] == 1


@pytest.mark.asyncio
async def test_messages_are_dropped_once_the_account_rate_is_exhausted() -> None:
    manager, repos = build_manager()
    # One reaction, then no token for an hour: the second message must be
    # dropped instead of queued behind a waiting task.
    manager._bucket_capacity = 1.0
    manager._bucket_refill_seconds = 3600.0
    client = repos.accounts.client

    first = await manager.handle_message(
        "acc_1", -1001234567890, 1, None, 555, "loggroup", "Log Group"
    )
    second = await manager.handle_message(
        "acc_1", -1000987654321, 2, None, 777, "othergroup", "Other Group"
    )

    assert first is True
    assert second is False
    assert len(client.reactions) == 1
    assert manager.diag.snapshot()["counters"]["skip:rate_limited"] == 1


@pytest.mark.asyncio
async def test_write_forbidden_chat_is_parked_and_skipped() -> None:
    manager, repos = build_manager()
    client = repos.accounts.client
    client.error = ChatWriteForbiddenError(request=None)

    first = await manager.handle_message(
        "acc_1", -1001234567890, 1, None, 555, "loggroup", "Log Group"
    )
    assert first is False
    assert ("acc_1", -1001234567890) in manager._forbidden_chats

    # Even though the account would now succeed, the chat stays parked so the
    # reaction budget is not spent on a chat we cannot post in.
    client.error = None
    second = await manager.handle_message(
        "acc_1", -1001234567890, 2, None, 777, "loggroup", "Log Group"
    )

    assert second is False
    assert client.reactions == []
    # One for the refusal that parked the chat, one for the message skipped
    # because the chat is parked.
    assert manager.diag.snapshot()["counters"]["skip:forbidden_chat"] == 2


@pytest.mark.asyncio
async def test_invalid_reaction_retries_with_an_emoji_the_chat_allows() -> None:
    client = TelethonAccountClient("session-string", 1, "hash")
    sent: List[str] = []

    class FakeTelegramClient:
        def __init__(self) -> None:
            self.send_attempts = 0

        async def __call__(self, request: Any) -> Any:
            if isinstance(request, SendReactionRequest):
                self.send_attempts += 1
                if self.send_attempts == 1:
                    raise ReactionInvalidError(request=None)
                sent.append(request.reaction[0].emoticon)
                return None
            if isinstance(request, GetFullChannelRequest):
                return SimpleNamespace(
                    full_chat=SimpleNamespace(
                        available_reactions=types.ChatReactionsSome(
                            reactions=[types.ReactionEmoji(emoticon="🔥")]
                        )
                    )
                )
            raise AssertionError(f"unexpected request: {request!r}")

    client._client = FakeTelegramClient()  # type: ignore[assignment]

    await client._send_reaction_once(
        types.InputPeerChannel(123, 456), -1001234567890, 7, "👍"
    )

    assert sent == ["🔥"]
