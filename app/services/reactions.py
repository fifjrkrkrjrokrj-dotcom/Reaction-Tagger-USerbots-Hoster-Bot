"""Reaction settings, live reaction engine and manual test reactions."""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Set

from telethon import events
from telethon.errors import (
    ChatWriteForbiddenError,
    FloodWaitError,
    UserBannedInChannelError,
)
from telethon.tl import types

from app.accounts.manager import AccountManager
from app.constants import DEFAULT_REACTION_EMOJIS
from app.db.repositories import Repositories

logger = logging.getLogger(__name__)

_TEXT_RE = re.compile(r"[A-Za-z0-9]")


class ReactionError(RuntimeError):
    pass


class _TokenBucket:
    """Async per-account reaction limiter.

    A token bucket lets an account answer a short burst immediately (so a new
    message is reacted to without a long delay) and then settles into a steady
    per-account rate.  The defaults are deliberately conservative: Telegram does
    not publish an exact reaction limit, but community measurements put safe
    userbot traffic around 20-30 reactions per minute per account.
    """

    def __init__(self, capacity: float, refill_seconds: float) -> None:
        self.capacity = max(1.0, float(capacity))
        self.refill_seconds = max(0.001, float(refill_seconds))
        self.refill_rate = 1.0 / self.refill_seconds
        self.tokens = self.capacity
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                elapsed = now - self.updated
                if elapsed > 0:
                    self.tokens = min(
                        self.capacity, self.tokens + elapsed * self.refill_rate
                    )
                    self.updated = now
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                wait = (1.0 - self.tokens) / self.refill_rate
                await asyncio.sleep(max(0.01, wait))

    async def try_acquire(self) -> bool:
        """Take a token if one is free, without ever waiting for it.

        The reaction path must not wait for a token: a waiting task holds the
        account lock, a backlog of queued messages grows behind it, and every
        message that finally runs is either reacted to minutes later or skipped
        in bulk the moment Telegram answers with a FloodWait.  Dropping the
        message instead keeps the engine bounded and the account rate safe.
        """
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self.updated
            if elapsed > 0:
                self.tokens = min(
                    self.capacity, self.tokens + elapsed * self.refill_rate
                )
                self.updated = now
            if self.tokens >= 1.0:
                self.tokens -= 1.0
                return True
            return False

    def drain(self) -> None:
        """Remove all tokens (used after Telegram asks us to slow down)."""
        self.tokens = 0.0
        self.updated = time.monotonic()


def is_real_user_sender(sender: Any, sender_id: Optional[int]) -> bool:
    """Return True only for messages sent by a real human account.

    Messages from bots, channels, deleted accounts and anonymous admins are
    skipped.  When ``sender`` is ``None`` we cannot prove whether a positive
    ``sender_id`` is a human or a bot (both have positive user IDs), so we
    return ``False`` unless the caller resolved the ``User`` entity first.
    """
    if sender is None:
        return False
    if not isinstance(sender, types.User):
        return False
    if bool(getattr(sender, "bot", False)):
        return False
    if bool(getattr(sender, "deleted", False)):
        return False
    try:
        uid = int(getattr(sender, "id", sender_id) or 0)
    except (TypeError, ValueError):
        return False
    # 777000 is Telegram Service, 1087968824 is GroupAnonymousBot, 136817688 is Channel_Bot
    if uid in (777000, 1087968824, 136817688):
        return False
    return uid > 0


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


class ReactionDiagnostics:
    """Cheap in-memory counters that explain the reaction pipeline.

    Every counter resets when the process restarts.  They exist so the
    Statistics screen can show, live, how many messages reached the engine, how
    many were dropped by each filter and how many reactions Telegram actually
    accepted.  Without this the pipeline is completely invisible and "reactions
    are not working" cannot be told apart from "no messages arrived".
    """

    def __init__(self) -> None:
        self._started = time.monotonic()
        self._counters: Dict[str, int] = {}

    @property
    def uptime(self) -> float:
        return time.monotonic() - self._started

    def bump(self, key: str, amount: int = 1) -> None:
        self._counters[key] = self._counters.get(key, 0) + int(amount)

    def snapshot(self) -> Dict[str, Any]:
        return {"uptime": self.uptime, "counters": dict(self._counters)}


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
        self.diag = ReactionDiagnostics()
        # Per-account hard cap.  Telegram does not publish an exact reaction
        # limit, but the safe userbot rate measured by the community is around
        # 20-30 reactions per minute per account.  We stay at the low end: a
        # burst of 2 reactions is allowed immediately, then a token refills
        # every 3 seconds (20/minute).  Going above this is what produced the
        # endless FLOOD_WAIT:3/4/5 loop that starved every reaction.
        self._max_reactions_per_minute = 20.0
        self._bucket_capacity = 2.0
        self._bucket_refill_seconds = 60.0 / self._max_reactions_per_minute
        # A single busy group must not consume an account's whole budget, and
        # several accounts watching the same group must not react 10 times to
        # the same message.  One reaction per chat per window covers both.
        self._chat_cooldown_seconds = 15.0
        # Chats the account cannot post in (ChatWriteForbidden / banned) are
        # parked instead of retried on every single message.
        self._forbidden_ttl = 1800.0
        self._max_flood_wait = 3600.0
        self._cycle_seconds = 300.0
        self._max_cycle_users = 5000
        self._cache_ttl = 30.0
        self._account_cache: dict[str, tuple[float, Optional[Dict[str, Any]]]] = {}
        self._settings_cache: dict[tuple[int, str], tuple[float, Dict[str, Any]]] = {}
        self._group_cache: dict[
            tuple[int, int], tuple[float, Optional[Dict[str, Any]]]
        ] = {}
        self._reacted_users: dict[str, set[int]] = {}
        self._cycle_started: dict[str, float] = {}
        self._buckets: dict[str, _TokenBucket] = {}
        self._cooldown_until: dict[str, float] = {}
        self._chat_reacted: dict[tuple[int, int], float] = {}
        self._forbidden_chats: dict[tuple[str, int], float] = {}
        self._account_locks: dict[str, asyncio.Lock] = {}
        self._record_tasks: Set[asyncio.Task] = set()

    async def _get_account_cached(self, account_id: str) -> Optional[Dict[str, Any]]:
        now = time.monotonic()
        cached = self._account_cache.get(account_id)
        if cached is not None and (now - cached[0]) < self._cache_ttl:
            return cached[1]
        doc = await self._repos.accounts.get_any(account_id)
        self._account_cache[account_id] = (now, doc)
        return doc

    async def _group_doc(self, owner_id: int, chat_id: int) -> Optional[Dict[str, Any]]:
        """Return the stored group document for a chat (cached).

        Reaction settings are edited per registered group and stored under the
        group document id, and the document also carries the ``access_hash``
        peer that lets a reaction be sent even when the live event could not
        resolve the entity.  Auto-reactions fire for every chat an account can
        see, so unregistered chats simply fall back to the numeric chat id and
        the default settings.
        """
        key = (int(owner_id), int(chat_id))
        now = time.monotonic()
        cached = self._group_cache.get(key)
        if cached is not None and (now - cached[0]) < self._cache_ttl:
            return cached[1]
        doc = await self._repos.groups.get_by_chat(int(owner_id), int(chat_id))
        self._group_cache[key] = (now, doc)
        return doc

    async def settings(self, owner_id: int, group_id: str) -> Dict[str, Any]:
        key = (int(owner_id), str(group_id))
        now = time.monotonic()
        cached = self._settings_cache.get(key)
        if cached is not None and (now - cached[0]) < self._cache_ttl:
            return cached[1]
        doc = await self._repos.reaction_settings.get(owner_id, group_id)
        result = doc or default_settings(group_id)
        self._settings_cache[key] = (now, result)
        return result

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
        self._settings_cache[(int(owner_id), str(group_id))] = (time.monotonic(), doc)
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
        account = await self._get_account_cached(account_id)
        if account is None or not account.get("enabled", True):
            self.diag.bump("skip:account")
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
                self.diag.bump("skip:cooldown")
                logger.debug(
                    "account %s cooling down for %.0fs after FloodWait",
                    account_id,
                    cooldown - now,
                )
                return False

            # Chats this account has already been refused in (not a member, or
            # posting restricted) are parked for a while.  Retrying them on
            # every message burned the whole reaction budget and produced
            # thousands of ChatWriteForbiddenError rows.
            forbidden_key = (account_id, int(chat_id))
            forbidden_until = self._forbidden_chats.get(forbidden_key, 0.0)
            if forbidden_until:
                if now < forbidden_until:
                    self.diag.bump("skip:forbidden_chat")
                    return False
                self._forbidden_chats.pop(forbidden_key, None)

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
                    self.diag.bump("skip:duplicate_sender")
                    return False
                if len(reacted) >= self._max_cycle_users:
                    reacted.clear()
                    self._cycle_started[cycle_key] = now

            # One reaction per chat per window.  Without this a single busy
            # group (or ten accounts watching the same group) could spend the
            # whole per-account budget on the same conversation.
            chat_key = (owner_id, int(chat_id))
            last_chat_reaction = self._chat_reacted.get(chat_key, 0.0)
            if last_chat_reaction and (now - last_chat_reaction) < self._chat_cooldown_seconds:
                self.diag.bump("skip:chat_cooldown")
                return False

            group = await self._group_doc(owner_id, int(chat_id))
            group_id = str(group["_id"]) if group else str(chat_id)
            settings = await self.settings(owner_id, group_id)
            if not settings.get("enabled", True):
                self.diag.bump("skip:group_disabled")
                return False
            if random.random() > float(settings.get("probability", 1.0)):
                self.diag.bump("skip:probability")
                return False

            client = self._accounts.get_runtime(account_id)
            if client is None:
                self.diag.bump("skip:no_client")
                return False

            # Prefer the live event peer, but fall back to the peer stored during
            # a group sync.  That cached ``access_hash`` makes the reaction go
            # through even when the client could not resolve the entity itself
            # (cold cache, archived chat, freshly joined supergroup).
            if peer is None and group is not None:
                peer = group.get("peer")

            # Per-account hard cap.  Non-blocking on purpose: waiting for a
            # token would hold the account lock and let a backlog of messages
            # pile up, and every one of them would then be dropped in bulk when
            # Telegram answers with a FloodWait.  Dropping the excess message
            # right here keeps the account inside its safe rate instead.
            bucket = self._buckets.get(account_id)
            if (
                bucket is None
                or bucket.capacity != self._bucket_capacity
                or bucket.refill_seconds != self._bucket_refill_seconds
            ):
                bucket = _TokenBucket(
                    self._bucket_capacity, self._bucket_refill_seconds
                )
                self._buckets[account_id] = bucket
            if not await bucket.try_acquire():
                self.diag.bump("skip:rate_limited")
                return False

            delay = float(settings.get("delay_seconds", 0) or 0)
            if delay > 0:
                await asyncio.sleep(min(delay, 60.0))
            # Small jitter prevents multiple accounts from hitting Telegram at the exact same millisecond.
            await asyncio.sleep(random.uniform(0.1, 0.5))

            # Mark this sender and this chat as covered before the network call,
            # so concurrent messages (including from other accounts watching the
            # same group) cannot bypass the distinct-user and chat rules.
            if sender_id is not None:
                reacted.add(sender_id)
            self._chat_reacted[chat_key] = time.monotonic()

            emojis = list(settings.get("emojis") or DEFAULT_REACTION_EMOJIS)
            emoji = random.choice(emojis)
            try:
                await client.send_reaction(peer, int(chat_id), int(message_id), emoji)
            except FloodWaitError as exc:
                # Allow this sender to be retried later and drain the bucket so
                # the account does not immediately burst again after cooldown.
                if sender_id is not None:
                    reacted.discard(sender_id)
                bucket.drain()
                wait = min(
                    max(1.0, float(getattr(exc, "seconds", 60) or 60)),
                    self._max_flood_wait,
                )
                self._cooldown_until[account_id] = time.monotonic() + wait
                self.diag.bump("floodwait")
                self._record(
                    owner_id,
                    account_id,
                    group_id,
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
            except (ChatWriteForbiddenError, UserBannedInChannelError) as exc:
                # The account is not allowed to post in this chat (not a member,
                # posting restricted, or banned).  No amount of retrying fixes
                # that, so park the chat for this account and stop spending the
                # reaction budget on it.
                if sender_id is not None:
                    reacted.discard(sender_id)
                self._forbidden_chats[forbidden_key] = (
                    time.monotonic() + self._forbidden_ttl
                )
                self.diag.bump("skip:forbidden_chat")
                self._record(
                    owner_id,
                    account_id,
                    group_id,
                    int(chat_id),
                    int(message_id),
                    emoji,
                    "failed",
                    type(exc).__name__,
                )
                logger.info(
                    "account %s cannot post in chat %s (%s); parked for %.0fs",
                    account_id,
                    chat_id,
                    type(exc).__name__,
                    self._forbidden_ttl,
                )
                return False
            except Exception as exc:  # noqa: BLE001
                if sender_id is not None:
                    reacted.discard(sender_id)
                self.diag.bump("failed")
                self._record(
                    owner_id,
                    account_id,
                    group_id,
                    int(chat_id),
                    int(message_id),
                    emoji,
                    "failed",
                    type(exc).__name__,
                )
                return False

            self.diag.bump("sent")
            self._record(
                owner_id,
                account_id,
                group_id,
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
            # Messaging limits (SpamBot / Saved Messages FloodWait) must NEVER
            # pause reactions: SendReactionRequest still works on limited accounts.
            logger.debug(
                "saved-message log on %s hit FloodWait (%ss); skipping log",
                account_id,
                getattr(exc, "seconds", 0),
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
        self.diag = ReactionDiagnostics()
        self._handlers: Dict[str, List[Any]] = {}
        self._handler_clients: Dict[str, Any] = {}
        self._lock = asyncio.Lock()
        # Cache whether a numeric sender_id belongs to a real human user so
        # we only ever call event.get_sender() once per unknown sender.
        self._sender_human_cache: Dict[int, bool] = {}
        self._max_sender_cache = 10_000
        # asyncio only keeps weak references to tasks.  Without a strong
        # reference a reaction task can be garbage-collected while it waits for
        # its throttle sleep, which makes reactions silently disappear.
        self._tasks: Set[asyncio.Task] = set()

    @property
    def handler_count(self) -> int:
        return len(self._handlers)

    def diagnostics(self) -> Dict[str, Any]:
        """Merge the engine and manager counters into one snapshot.

        The manager counter object is looked up defensively so test doubles and
        alternative managers keep working.
        """
        merged: Dict[str, int] = {}
        uptime = self.diag.uptime
        for source in (self.diag, getattr(self._manager, "diag", None)):
            if source is None:
                continue
            snapshot = source.snapshot()
            uptime = max(uptime, float(snapshot.get("uptime") or 0.0))
            for key, value in (snapshot.get("counters") or {}).items():
                merged[key] = merged.get(key, 0) + int(value)
        return {"uptime": uptime, "handlers": len(self._handlers), "counters": merged}

    async def start(self) -> None:
        await self.refresh()

    async def stop(self) -> None:
        async with self._lock:
            self._remove_all()
            self._handlers.clear()
            self._handler_clients.clear()

    async def refresh(self, account_id: Optional[str] = None) -> None:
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
                logger.info("reaction handler registered for account %s", account_id)
            logger.info(
                "reaction engine active for %s account(s): %s",
                len(self._handlers),
                ", ".join(sorted(self._handlers)) or "none",
            )

    def _cache_sender_kind(self, sender_id: int, is_human: bool) -> None:
        if len(self._sender_human_cache) >= self._max_sender_cache:
            self._sender_human_cache.clear()
        self._sender_human_cache[int(sender_id)] = bool(is_human)

    def _make_handler(self, account_id: str):
        async def handler(event: Any) -> None:
            try:
                self.diag.bump("seen")
                # React in every group/channel, public or private.  Skip only
                # genuine one-to-one private chats.
                if getattr(event, "is_private", False) is True:
                    self.diag.bump("skip:private")
                    return
                # Never react to outgoing messages sent by the userbot itself.
                if getattr(event, "out", False) is True:
                    self.diag.bump("skip:outgoing")
                    return
                chat_id = getattr(event, "chat_id", None)
                if chat_id is None:
                    self.diag.bump("skip:no_chat")
                    return
                message = getattr(event, "message", None)
                if message is None or not getattr(message, "id", None):
                    self.diag.bump("skip:no_message")
                    return
                if getattr(message, "out", False) is True:
                    self.diag.bump("skip:outgoing")
                    return
                # Skip service messages (join/leave/pin) and channel posts.
                if isinstance(message, types.MessageService) or getattr(message, "action", None) is not None:
                    self.diag.bump("skip:service")
                    return
                if getattr(message, "post", False):
                    self.diag.bump("skip:channel_post")
                    return
                # Skip messages sent via inline bots (e.g. @like, @vote)
                if getattr(message, "via_bot_id", None) is not None:
                    self.diag.bump("skip:via_bot")
                    return
                from_id = getattr(message, "from_id", None)
                if isinstance(from_id, (types.PeerChannel, types.PeerChat)):
                    self.diag.bump("skip:anonymous")
                    return

                # Do not react to a large backlog of old messages after a slow
                # start, a reconnect or a FloodWait.  Live messages are always
                # well within this window.
                message_date = getattr(message, "date", None)
                if isinstance(message_date, datetime):
                    try:
                        age = (
                            datetime.now(timezone.utc) - message_date
                        ).total_seconds()
                    except (TypeError, ValueError):
                        age = 0.0
                    if age > 300:
                        self.diag.bump("skip:too_old")
                        return

                sender_id = getattr(event, "sender_id", None)
                if sender_id is None:
                    sender_id = getattr(message, "sender_id", None)

                # Skip known bot/service IDs (Telegram Notifications, GroupAnonymousBot, Channel_Bot)
                if sender_id in (777000, 1087968824, 136817688):
                    self.diag.bump("skip:service_sender")
                    return

                # React only to real people.  Bot messages, channel posts and
                # anonymous-admin posts are not real users, so ignore them.
                sender = getattr(event, "sender", None)
                if sender is None:
                    sender = getattr(message, "sender", None)

                if sender is not None:
                    human = is_real_user_sender(sender, sender_id)
                    if sender_id is not None:
                        self._cache_sender_kind(int(sender_id), human)
                    if not human:
                        self.diag.bump("skip:not_human")
                        return
                elif sender_id is not None:
                    uid = int(sender_id)
                    if uid <= 0 or uid in (777000, 1087968824, 136817688):
                        self.diag.bump("skip:service_sender")
                        return
                    cached = self._sender_human_cache.get(uid)
                    if cached is False:
                        self.diag.bump("skip:not_human")
                        return
                    if cached is None:
                        get_sender = getattr(event, "get_sender", None)
                        if callable(get_sender):
                            try:
                                sender = await get_sender()
                            except Exception:  # noqa: BLE001
                                sender = None
                        if sender is not None:
                            human = is_real_user_sender(sender, uid)
                            self._cache_sender_kind(uid, human)
                            if not human:
                                self.diag.bump("skip:not_human")
                                return
                        # The entity could not be resolved, but a positive user
                        # id that is not a known service account is a real
                        # person in the vast majority of cases.  React instead
                        # of silently dropping the message.
                else:
                    self.diag.bump("skip:no_sender")
                    return

                chat = getattr(event, "chat", None)
                chat_username = (
                    getattr(chat, "username", None) if chat is not None else None
                )
                chat_title = (
                    getattr(chat, "title", None) if chat is not None else None
                )
                self.diag.bump("queued")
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
