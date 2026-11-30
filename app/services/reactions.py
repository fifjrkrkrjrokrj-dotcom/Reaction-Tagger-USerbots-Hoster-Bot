"""Reaction settings, live reaction engine and manual test reactions."""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from typing import Any, Dict, Iterable, List, Optional, Set

from telethon import events
from telethon.errors import FloodWaitError

from app.accounts.manager import AccountManager
from app.constants import DEFAULT_REACTION_EMOJIS
from app.db.repositories import Repositories

logger = logging.getLogger(__name__)

_TEXT_RE = re.compile(r"[A-Za-z0-9]")


class ReactionError(RuntimeError):
    pass


def parse_emojis(raw: str) -> List[str]:
    tokens = [token for token in re.split(r"[\s,]+", (raw or "").strip()) if token]
    cleaned: List[str] = []
    for token in tokens:
        if len(token) > 8:
            raise ReactionError("Each reaction must be a single emoji.")
        if _TEXT_RE.search(token):
            raise ReactionError("Reactions must be emoji characters, not words.")
        if token not in cleaned:
            cleaned.append(token)
    if not cleaned:
        raise ReactionError("Send at least one emoji.")
    if len(cleaned) > 5:
        raise ReactionError("Telegram allows at most 5 reaction emojis per setting.")
    return cleaned


def default_settings(group_id: str) -> Dict[str, Any]:
    return {
        "_id": None,
        "group_id": group_id,
        "emojis": list(DEFAULT_REACTION_EMOJIS),
        "probability": 1.0,
        "delay_seconds": 0.0,
        "enabled": True,
    }


def message_link(chat_id: int, message_id: int, username: Optional[str] = None) -> str:
    """Build a t.me link for a group/channel message.

    Public chats use the username form.  Private supergroups/channels use the
    ``/c/<internal_id>/`` form.  Basic groups have no official web link, so the
    private form is still used as a best-effort log entry.
    """
    if username:
        clean = str(username).lstrip("@").strip()
        if clean:
            return f"https://t.me/{clean}/{int(message_id)}"

    raw = str(int(chat_id))
    if raw.startswith("-100"):
        internal = raw[4:]
    elif raw.startswith("-"):
        internal = raw[1:]
    else:
        internal = raw
    return f"https://t.me/c/{internal}/{int(message_id)}"


class ReactionManager:
    def __init__(self, repos: Repositories, accounts: AccountManager) -> None:
        self._repos = repos
        self._accounts = accounts
        # Per-account throttling and per-chat "one reaction per sender per cycle"
        # tracking.  This maximises the number of distinct users that get a
        # reaction while keeping the request rate low enough to avoid FloodWait.
        self._min_interval = 6.0
        self._max_interval = 10.0
        self._max_flood_wait = 3600.0
        self._cycle_seconds = 3600.0
        self._max_cycle_users = 5000
        self._reacted_users: dict[str, set[int]] = {}
        self._cycle_started: dict[str, float] = {}
        self._last_reaction_at: dict[str, float] = {}
        self._cooldown_until: dict[str, float] = {}
        self._account_locks: dict[str, asyncio.Lock] = {}
        self._record_tasks: Set[asyncio.Task] = set()

    async def settings(self, owner_id: int, group_id: str) -> Dict[str, Any]:
        doc = await self._repos.reaction_settings.get(owner_id, group_id)
        return doc or default_settings(group_id)

    async def update_settings(
        self,
        owner_id: int,
        group_id: str,
        *,
        emojis: Optional[Iterable[str]] = None,
        probability: Optional[float] = None,
        delay_seconds: Optional[float] = None,
        enabled: Optional[bool] = None,
    ) -> Dict[str, Any]:
        current = await self.settings(owner_id, group_id)
        final_emojis = list(emojis) if emojis is not None else list(current["emojis"])
        final_probability = (
            float(probability) if probability is not None else float(current["probability"])
        )
        final_delay = (
            float(delay_seconds)
            if delay_seconds is not None
            else float(current["delay_seconds"])
        )
        final_enabled = bool(enabled) if enabled is not None else bool(current["enabled"])

        if not final_emojis:
            raise ReactionError("At least one emoji is required.")
        if not 0.0 <= final_probability <= 1.0:
            raise ReactionError("Probability must be between 0 and 1.")
        if not 0.0 <= final_delay <= 60.0:
            raise ReactionError("Delay must be between 0 and 60 seconds.")

        doc = await self._repos.reaction_settings.upsert(
            owner_id,
            group_id,
            emojis=final_emojis,
            probability=final_probability,
            delay_seconds=final_delay,
            enabled=final_enabled,
        )
        await self._log(
            owner_id,
            "reaction_settings_updated",
            group_id,
            {"group_id": group_id},
        )
        return doc

    async def react_now(
        self, owner_id: int, group_id: str, account_id: str
    ) -> Dict[str, Any]:
        group = await self._repos.groups.get(owner_id, group_id)
        if group is None:
            raise ReactionError("Group not found.")
        client = self._accounts.get_runtime(account_id)
        if client is None:
            raise ReactionError("That account is not connected.")
        settings = await self.settings(owner_id, group_id)
        emoji = random.choice(list(settings["emojis"]))
        try:
            message_id = await client.latest_message_id(
                group.get("peer"), int(group["chat_id"])
            )
        except Exception as exc:  # noqa: BLE001
            raise ReactionError("Could not read the latest message in that group.") from exc
        if not message_id:
            raise ReactionError("There are no messages to react to in that group.")
        try:
            await client.send_reaction(
                group.get("peer"), int(group["chat_id"]), int(message_id), emoji
            )
        except FloodWaitError as exc:
            self._record(
                owner_id,
                account_id,
                group_id,
                int(group["chat_id"]),
                int(message_id),
                emoji,
                "failed",
                f"FLOOD_WAIT:{getattr(exc, 'seconds', 0)}",
            )
            raise ReactionError(
                f"Telegram asked to wait {getattr(exc, 'seconds', 0)} seconds."
            ) from exc
        except Exception as exc:  # noqa: BLE001
            self._record(
                owner_id,
                account_id,
                group_id,
                int(group["chat_id"]),
                int(message_id),
                emoji,
                "failed",
                type(exc).__name__,
            )
            raise ReactionError("Telegram rejected the reaction.") from exc

        self._record(
            owner_id,
            account_id,
            group_id,
            int(group["chat_id"]),
            int(message_id),
            emoji,
            "sent",
            None,
        )
        await self._log_to_saved(
            client,
            account_id,
            int(group["chat_id"]),
            int(message_id),
            emoji,
            group.get("username"),
            group.get("title"),
        )
        return {"emoji": emoji, "message_id": message_id}

    async def handle_message(
        self,
        account_id: str,
        chat_id: int,
        message_id: int,
        peer: Any = None,
        sender_id: Optional[int] = None,
        chat_username: Optional[str] = None,
        chat_title: Optional[str] = None,
    ) -> bool:
        # Auto-react mode: every group/channel the account can see is eligible.
        # No manual group registration or account assignment is required.
        account = await self._repos.accounts.get_any(account_id)
        if account is None or not account.get("enabled", True):
            return False
        owner_id = int(account["owner_id"])

        # One lock per account serialises every reaction for that account.  This
        # is what actually prevents FloodWait: concurrent tasks can no longer
        # all read the same "last reaction" timestamp and fire together.
        lock = self._account_locks.setdefault(account_id, asyncio.Lock())
        async with lock:
            now = time.monotonic()

            cooldown = self._cooldown_until.get(account_id, 0.0)
            if now < cooldown:
                logger.debug(
                    "account %s cooling down for %.0fs after FloodWait",
                    account_id,
                    cooldown - now,
                )
                return False

            # Distinct-user coverage: react to a sender at most once per cycle.
            # This spreads reactions across as many users as possible instead of
            # hammering the same person, which is what triggers FloodWait.
            cycle_key = f"{account_id}:{chat_id}"
            started = self._cycle_started.get(cycle_key, 0.0)
            if started and (now - started) >= self._cycle_seconds:
                self._reacted_users.pop(cycle_key, None)
                self._cycle_started.pop(cycle_key, None)
                started = 0.0
            reacted = self._reacted_users.setdefault(cycle_key, set())
            if not started:
                self._cycle_started[cycle_key] = now
            if sender_id is not None:
                if sender_id in reacted:
                    return False
                if len(reacted) >= self._max_cycle_users:
                    reacted.clear()
                    self._cycle_started[cycle_key] = now

            settings = await self.settings(owner_id, str(chat_id))
            if not settings.get("enabled", True):
                return False
            if random.random() > float(settings.get("probability", 1.0)):
                return False

            client = self._accounts.get_runtime(account_id)
            if client is None:
                return False

            # Per-account throttling: never react faster than a random interval
            # in [_min_interval, _max_interval].  Holding the account lock while
            # sleeping guarantees requests are actually spaced out.
            interval = random.uniform(self._min_interval, self._max_interval)
            last_at = self._last_reaction_at.get(account_id, 0.0)
            wait_for = interval - (now - last_at)
            if wait_for > 0:
                await asyncio.sleep(wait_for)

            delay = float(settings.get("delay_seconds", 0) or 0)
            if delay > 0:
                await asyncio.sleep(min(delay, 60.0))
            await asyncio.sleep(random.uniform(0.0, 0.25))

            # Mark this sender as covered and update the throttle timestamp
            # before the network call, so concurrent messages cannot bypass the
            # limits.
            if sender_id is not None:
                reacted.add(sender_id)
            self._last_reaction_at[account_id] = time.monotonic()

            emojis = list(settings.get("emojis") or DEFAULT_REACTION_EMOJIS)
            emoji = random.choice(emojis)
            try:
                await client.send_reaction(peer, int(chat_id), int(message_id), emoji)
            except FloodWaitError as exc:
                # Allow this sender to be retried later.
                if sender_id is not None:
                    reacted.discard(sender_id)
                wait = min(
                    max(1.0, float(getattr(exc, "seconds", 60) or 60)),
                    self._max_flood_wait,
                )
                self._cooldown_until[account_id] = time.monotonic() + wait
                self._record(
                    owner_id,
                    account_id,
                    str(chat_id),
                    int(chat_id),
                    int(message_id),
                    emoji,
                    "failed",
                    f"FLOOD_WAIT:{int(wait)}",
                )
                logger.warning(
                    "account %s hit FloodWait; pausing reactions for %.0fs",
                    account_id,
                    wait,
                )
                return False
            except Exception as exc:  # noqa: BLE001
                if sender_id is not None:
                    reacted.discard(sender_id)
                self._record(
                    owner_id,
                    account_id,
                    str(chat_id),
                    int(chat_id),
                    int(message_id),
                    emoji,
                    "failed",
                    type(exc).__name__,
                )
                return False

            self._record(
                owner_id,
                account_id,
                str(chat_id),
                int(chat_id),
                int(message_id),
                emoji,
                "sent",
                None,
            )
            await self._log_to_saved(
                client,
                account_id,
                int(chat_id),
                int(message_id),
                emoji,
                chat_username,
                chat_title,
            )
            return True

    async def _log_to_saved(
        self,
        client: Any,
        account_id: str,
        chat_id: int,
        message_id: int,
        emoji: str,
        chat_username: Optional[str],
        chat_title: Optional[str],
    ) -> None:
        """Send the reacted message link to this account's Saved Messages."""
        try:
            link = message_link(chat_id, message_id, chat_username)
            title = str(chat_title or chat_id).strip()
            text = (
                "✅ Reaction sent\n\n"
                f"Group: {title}\n"
                f"Reaction: {emoji}\n"
                f"Link: {link}"
            )
            await client.log_to_saved(text)
        except FloodWaitError as exc:
            wait = min(
                max(1.0, float(getattr(exc, "seconds", 60) or 60)),
                self._max_flood_wait,
            )
            self._cooldown_until[account_id] = time.monotonic() + wait
            logger.warning(
                "saved-message log on %s hit FloodWait; pausing for %.0fs",
                account_id,
                wait,
            )
        except Exception as exc:  # noqa: BLE001 - logging must never break reactions
            logger.debug(
                "saved-message log failed on account %s: %s",
                account_id,
                type(exc).__name__,
            )

    def _record(
        self,
        owner_id: int,
        account_id: str,
        group_id: str,
        chat_id: int,
        message_id: int,
        emoji: str,
        status: str,
        error: Optional[str],
    ) -> None:
        # History writes must never block the reaction path or the event loop.
        async def _write() -> None:
            try:
                await self._repos.reaction_history.record(
                    owner_id,
                    account_id=account_id,
                    group_id=group_id,
                    chat_id=chat_id,
                    message_id=message_id,
                    emoji=emoji,
                    status=status,
                    error=error,
                )
            except Exception as exc:  # noqa: BLE001
                logger.error("reaction history write failed: %s", type(exc).__name__)

        try:
            task = asyncio.create_task(_write())
        except RuntimeError:
            return
        self._record_tasks.add(task)
        task.add_done_callback(self._record_tasks.discard)

    async def _log(
        self, owner_id: int, action: str, detail: str, meta: Optional[dict] = None
    ) -> None:
        try:
            await self._repos.activity_logs.log(owner_id, action, detail, meta)
        except Exception as exc:  # noqa: BLE001
            logger.error("activity log write failed: %s", type(exc).__name__)


class ReactionEngine:
    """Registers one NewMessage handler per connected account.

    Handlers are added and removed as accounts connect or disconnect, which
    keeps the engine restart-safe: everything is loaded from MongoDB.
    """

    def __init__(self, manager: ReactionManager, accounts: AccountManager) -> None:
        self._manager = manager
        self._accounts = accounts
        self._handlers: Dict[str, List[Any]] = {}
        self._handler_clients: Dict[str, Any] = {}
        self._lock = asyncio.Lock()
        # asyncio only keeps weak references to tasks.  Without a strong
        # reference a reaction task can be garbage-collected while it waits for
        # its throttle sleep, which makes reactions silently disappear.
        self._tasks: Set[asyncio.Task] = set()

    async def start(self) -> None:
        await self.refresh()

    async def stop(self) -> None:
        async with self._lock:
            self._remove_all()
            self._handlers.clear()
            self._handler_clients.clear()

    async def refresh(self) -> None:
        async with self._lock:
            current = self._accounts.runtimes()

            # Remove handlers for accounts that disconnected, were deleted or
            # reconnected with a brand-new Telethon client.  Without the client
            # check a reconnect would leave the new client without a handler.
            for account_id in list(self._handlers):
                runtime = current.get(account_id)
                if runtime is None:
                    self._remove_account(account_id)
                elif self._handler_clients.get(account_id) is not runtime.client:
                    self._remove_account(account_id)

            # Add handlers only for accounts that do not have one yet.  Existing
            # handlers keep running, so messages are not missed while a new
            # account is being connected.
            for account_id, runtime in current.items():
                if account_id in self._handlers:
                    continue
                account = await self._accounts.get_account_by_id(account_id)
                if account is None or not account.get("enabled", True):
                    continue
                handler = self._make_handler(account_id)
                try:
                    runtime.client.add_event_handler(handler, events.NewMessage())
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "could not register reaction handler for %s: %s",
                        account_id,
                        type(exc).__name__,
                    )
                    continue
                self._handlers[account_id] = [handler]
                self._handler_clients[account_id] = runtime.client
            logger.info(
                "reaction engine active for %s account(s)", len(self._handlers)
            )

    def _make_handler(self, account_id: str):
        async def handler(event: Any) -> None:
            try:
                # React in every group/channel, public or private.  Skip only
                # genuine one-to-one private chats.
                if getattr(event, "is_private", False) is True:
                    return
                chat_id = getattr(event, "chat_id", None)
                if chat_id is None:
                    return
                message = getattr(event, "message", None)
                if message is None or not getattr(message, "id", None):
                    return
                sender_id = getattr(event, "sender_id", None)
                if sender_id is None:
                    message_obj = getattr(event, "message", None)
                    if message_obj is not None:
                        sender_id = getattr(message_obj, "sender_id", None)
                chat = getattr(event, "chat", None)
                chat_username = (
                    getattr(chat, "username", None) if chat is not None else None
                )
                chat_title = (
                    getattr(chat, "title", None) if chat is not None else None
                )
                task = asyncio.create_task(
                    self._manager.handle_message(
                        account_id,
                        int(chat_id),
                        int(message.id),
                        getattr(event, "input_chat", None),
                        sender_id,
                        chat_username,
                        chat_title,
                    )
                )
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)
            except Exception as exc:  # noqa: BLE001 - never break the client loop
                logger.warning(
                    "reaction handler error on %s: %s", account_id, type(exc).__name__
                )

        return handler

    def _remove_account(self, account_id: str) -> None:
        handlers = self._handlers.pop(account_id, [])
        client = self._handler_clients.pop(account_id, None)
        if client is None:
            return
        for handler in handlers:
            try:
                client.remove_event_handler(handler)
            except Exception:  # noqa: BLE001
                pass

    def _remove_all(self) -> None:
        for account_id in list(self._handlers):
            self._remove_account(account_id)
