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


class ReactionManager:
    def __init__(self, repos: Repositories, accounts: AccountManager) -> None:
        self._repos = repos
        self._accounts = accounts
        # Per-account throttling and per-chat "one reaction per sender per cycle"
        # tracking.  This maximises the number of distinct users that get a
        # reaction while keeping the request rate low enough to avoid FloodWait.
        self._min_interval = 6.0
        self._cycle_seconds = 3600.0
        self._max_cycle_users = 5000
        self._reacted_users: dict[str, set[int]] = {}
        self._cycle_started: dict[str, float] = {}
        self._last_reaction_at: dict[str, float] = {}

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
        return {"emoji": emoji, "message_id": message_id}

    async def handle_message(
        self,
        account_id: str,
        chat_id: int,
        message_id: int,
        peer: Any = None,
        sender_id: Optional[int] = None,
    ) -> bool:
        # Auto-react mode: every group/channel the account can see is eligible.
        # No manual group registration or account assignment is required.
        account = await self._repos.accounts.get_any(account_id)
        if account is None or not account.get("enabled", True):
            return False
        owner_id = int(account["owner_id"])

        # Distinct-user coverage: react to a sender at most once per cycle.
        # This spreads reactions across as many users as possible instead of
        # hammering the same person, which is what triggers FloodWait.
        cycle_key = f"{account_id}:{chat_id}"
        now = time.monotonic()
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

        # Per-account throttling: never react faster than _min_interval.
        last_at = self._last_reaction_at.get(account_id, 0.0)
        wait_for = self._min_interval - (now - last_at)
        if wait_for > 0:
            await asyncio.sleep(wait_for)
        now = time.monotonic()

        settings = await self.settings(owner_id, str(chat_id))
        if not settings.get("enabled", True):
            return False
        if random.random() > float(settings.get("probability", 1.0)):
            return False

        client = self._accounts.get_runtime(account_id)
        if client is None:
            return False

        delay = float(settings.get("delay_seconds", 0) or 0)
        if delay > 0:
            await asyncio.sleep(min(delay, 60.0))
        await asyncio.sleep(random.uniform(0.0, 0.12))

        # Mark this sender as covered and update the throttle timestamp *before*
        # the network call, so concurrent messages do not bypass the limits.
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
            self._record(
                owner_id,
                account_id,
                str(chat_id),
                int(chat_id),
                int(message_id),
                emoji,
                "failed",
                f"FLOOD_WAIT:{getattr(exc, 'seconds', 0)}",
            )
            logger.warning("reaction flood wait on account %s", account_id)
            return False
        except Exception as exc:  # noqa: BLE001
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
        return True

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
            asyncio.create_task(_write())
        except RuntimeError:
            pass

    async def _log(
        self, owner_id: int, action: str, detail: str, meta: Optional[dict] = None
    ) -> None:
        try:
            await self._repos.activity_logs.log(owner_id, action, detail, meta)
        except Exception as exc:  # noqa: BLE001
            logger.error("activity log write failed: %s", type(exc).__name__)


class ReactionEngine:
    """Registers one NewMessage handler per connected account.

    Handlers are rebuilt whenever an account connects or groups change, which
    keeps the engine stateless and restart-safe: everything is loaded from
    MongoDB.
    """

    def __init__(self, manager: ReactionManager, accounts: AccountManager) -> None:
        self._manager = manager
        self._accounts = accounts
        self._handlers: Dict[str, List[Any]] = {}
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        await self.refresh()

    async def stop(self) -> None:
        async with self._lock:
            self._remove_all()
            self._handlers.clear()

    async def refresh(self) -> None:
        async with self._lock:
            self._remove_all()
            self._handlers.clear()
            for account_id, runtime in self._accounts.runtimes().items():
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
                if sender_id is None and getattr(event, "message", None) is not None:
                    sender_id = getattr(event.message, "sender_id", None)
                asyncio.create_task(
                    self._manager.handle_message(
                        account_id,
                        int(chat_id),
                        int(message.id),
                        getattr(event, "input_chat", None),
                        sender_id,
                    )
                )
            except Exception as exc:  # noqa: BLE001 - never break the client loop
                logger.warning(
                    "reaction handler error on %s: %s", account_id, type(exc).__name__
                )

        return handler

    def _remove_all(self) -> None:
        for account_id, handlers in self._handlers.items():
            runtime = self._accounts.get_runtime(account_id)
            if runtime is None:
                continue
            for handler in handlers:
                try:
                    runtime.client.remove_event_handler(handler)
                except Exception:  # noqa: BLE001
                    pass
