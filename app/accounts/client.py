"""Resident Telethon client for one authorized account."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from telethon import TelegramClient, utils
from telethon.errors import FloodWaitError, ReactionInvalidError
from telethon.sessions import StringSession
from telethon.tl import types
from telethon.tl.functions.channels import GetFullChannelRequest
from telethon.tl.functions.messages import GetFullChatRequest, SendReactionRequest
from telethon.tl.types import (
    ChatReactionsSome,
    InputPeerChannel,
    InputPeerChat,
    InputPeerUser,
    ReactionEmoji,
)

from app.auth.gateway import AuthorizedUser, NotAuthorizedError
from app.auth.telethon_gateway import APP_VERSION, DEVICE_MODEL, SYSTEM_VERSION
from app.constants import DEFAULT_REACTION_EMOJIS

logger = logging.getLogger(__name__)


def peer_to_document(entity: Any) -> Dict[str, Any]:
    """Serialize an entity into a stable peer descriptor stored in MongoDB."""
    if isinstance(entity, types.Channel):
        return {
            "type": "channel",
            "id": int(entity.id),
            "access_hash": int(entity.access_hash or 0),
        }
    if isinstance(entity, types.Chat):
        return {"type": "chat", "id": int(entity.id)}
    if isinstance(entity, types.User):
        return {
            "type": "user",
            "id": int(entity.id),
            "access_hash": int(entity.access_hash or 0),
        }
    return {"type": "unknown", "id": int(utils.get_peer_id(entity))}


def build_input_peer(peer: Optional[Dict[str, Any]]) -> Optional[Any]:
    if not peer:
        return None
    kind = peer.get("type")
    try:
        if kind == "channel":
            return InputPeerChannel(int(peer["id"]), int(peer.get("access_hash") or 0))
        if kind == "chat":
            return InputPeerChat(int(peer["id"]))
        if kind == "user":
            return InputPeerUser(int(peer["id"]), int(peer.get("access_hash") or 0))
    except (KeyError, TypeError, ValueError):
        return None
    return None


class TelethonAccountClient:
    def __init__(
        self,
        session_string: str,
        api_id: int,
        api_hash: str,
        *,
        timeout: int = 20,
    ) -> None:
        self._session_string = session_string
        self._api_id = int(api_id)
        self._api_hash = str(api_hash)
        self._timeout = int(timeout)
        self._client: Optional[TelegramClient] = None
        # Reactions each chat actually accepts.  ``None`` means "unrestricted or
        # unknown", in which case the default emoji set is used.
        self._reaction_choices: Dict[int, Optional[List[str]]] = {}

    @property
    def client(self) -> TelegramClient:
        if self._client is None:
            raise RuntimeError("account client is not connected")
        return self._client

    async def connect(self) -> None:
        if self._client is None:
            self._client = TelegramClient(
                StringSession(self._session_string),
                self._api_id,
                self._api_hash,
                connection_retries=-1,
                request_retries=3,
                retry_delay=1,
                auto_reconnect=True,
                catch_up=True,
                timeout=self._timeout,
                flood_sleep_threshold=0,
                device_model=DEVICE_MODEL,
                system_version=SYSTEM_VERSION,
                app_version=APP_VERSION,
                lang_code="en",
                system_lang_code="en",
            )
        await self._client.connect()
        if not self._client.is_connected():
            raise ConnectionError("could not connect to Telegram")
        if not await self._client.is_user_authorized():
            raise NotAuthorizedError("session is not authorized")
        await self._warm_entity_cache()

    async def _warm_entity_cache(self, limit: int = 200) -> None:
        """Populate the entity cache so groups/channels can be resolved.

        A ``StringSession`` always starts with an empty entity cache.  Telethon
        needs the cached ``access_hash`` to build the ``InputPeer`` it sends a
        reaction with; when the cache is cold the request fails and the reaction
        is silently lost.  Warming the cache once per connect is what makes
        reactions work reliably for private supergroups and channels.  This is
        best effort: a FloodWait or transient error is logged and never breaks
        the connection.
        """
        client = self._client
        if client is None:
            return
        try:
            await client.get_dialogs(limit=int(limit))
            logger.debug("entity cache warmed")
        except FloodWaitError as exc:
            logger.warning(
                "entity cache warm-up hit FloodWait (%ss); peers will be "
                "resolved on demand",
                getattr(exc, "seconds", 0),
            )
        except Exception as exc:  # noqa: BLE001 - best effort
            logger.debug("entity cache warm-up skipped: %s", type(exc).__name__)

    async def _resolve_input_peer(self, chat_id: int) -> Any:
        """Resolve an ``InputPeer`` for ``chat_id``, refreshing the cache on miss."""
        try:
            return await self.client.get_input_entity(int(chat_id))
        except ValueError:
            # Entity cache miss: refresh it once, then retry.
            await self._warm_entity_cache()
            return await self.client.get_input_entity(int(chat_id))

    async def get_me(self) -> AuthorizedUser:
        me = await self.client.get_me()
        if me is None:
            raise NotAuthorizedError("Telegram did not return an account")
        session_string = StringSession.save(self.client.session)
        if not session_string:
            raise NotAuthorizedError("Telegram did not return a session")
        return AuthorizedUser(
            user_id=int(me.id),
            username=getattr(me, "username", None),
            first_name=getattr(me, "first_name", None),
            last_name=getattr(me, "last_name", None),
            phone=getattr(me, "phone", None),
            dc_id=getattr(self.client.session, "dc_id", None),
            session_string=session_string,
        )

    def session_string(self) -> str:
        return StringSession.save(self.client.session)

    def dc_id(self) -> Optional[int]:
        return getattr(self.client.session, "dc_id", None)

    def is_connected(self) -> bool:
        """Return whether the underlying Telethon connection is still alive."""
        client = self._client
        try:
            return bool(client is not None and client.is_connected())
        except Exception:  # noqa: BLE001 - a broken client counts as offline
            return False

    async def is_authorized(self) -> bool:
        """Return whether this client is connected and the session is valid."""
        if not self.is_connected():
            return False
        try:
            return bool(await self.client.is_user_authorized())
        except Exception:  # noqa: BLE001
            return False

    async def resolve_chat(self, target: str | int) -> Dict[str, Any]:
        entity = await self.client.get_entity(target)
        if isinstance(entity, types.User):
            raise ValueError("That is a user, not a group or channel.")
        title = getattr(entity, "title", None) or utils.get_display_name(entity)
        username = getattr(entity, "username", None)
        return {
            "chat_id": int(utils.get_peer_id(entity)),
            "title": str(title or "Untitled group"),
            "username": username,
            "peer": peer_to_document(entity),
            "is_channel": isinstance(entity, types.Channel),
            "is_megagroup": bool(getattr(entity, "megagroup", False)),
        }

    async def iter_chat_dialogs(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """List every group/channel this account can see.

        ``iter_dialogs`` without a ``folder`` argument walks the main list, all
        custom folders and the archived list, so groups that live inside folders
        or were archived are included too.  Only groups, supergroups and
        channels are returned; private user chats are skipped because reactions
        never target them.
        """
        results: List[Dict[str, Any]] = []
        async for dialog in self.client.iter_dialogs(limit=limit):
            entity = getattr(dialog, "entity", None)
            if not isinstance(entity, (types.Channel, types.Chat)):
                continue
            title = getattr(dialog, "name", None) or getattr(entity, "title", None)
            results.append(
                {
                    "chat_id": int(utils.get_peer_id(entity)),
                    "title": str(title or "Untitled chat"),
                    "username": getattr(entity, "username", None),
                    "peer": peer_to_document(entity),
                    "is_channel": isinstance(entity, types.Channel),
                    "is_megagroup": bool(getattr(entity, "megagroup", False)),
                }
            )
        return results

    async def log_to_saved(self, text: str) -> None:
        """Write a log entry to this account's own Saved Messages chat."""
        await self.client.send_message("me", text, link_preview=False)

    async def _allowed_reactions(
        self, input_peer: Any, chat_id: int
    ) -> Optional[List[str]]:
        """Return the emojis ``chat_id`` accepts, or ``None`` when unrestricted.

        Telegram rejects a reaction with ``ReactionInvalidError`` when the chat
        restricts reactions to a custom set.  Reading that set once per chat and
        caching it lets us retry with an emoji the chat actually allows instead
        of blindly falling back to 👍, which a custom set usually rejects too.
        """
        key = int(chat_id)
        try:
            return self._reaction_choices[key]
        except KeyError:
            pass

        available = None
        try:
            if isinstance(input_peer, InputPeerChannel):
                full = await self.client(GetFullChannelRequest(channel=input_peer))
                available = getattr(full.full_chat, "available_reactions", None)
            elif isinstance(input_peer, InputPeerChat):
                full = await self.client(GetFullChatRequest(chat_id=input_peer.chat_id))
                available = getattr(full.full_chat, "available_reactions", None)
        except Exception as exc:  # noqa: BLE001 - best effort, fall back below
            logger.debug(
                "could not read allowed reactions for chat %s: %s",
                chat_id,
                type(exc).__name__,
            )

        emojis: Optional[List[str]] = None
        if isinstance(available, ChatReactionsSome):
            emojis = [
                reaction.emoticon
                for reaction in available.reactions
                if isinstance(reaction, ReactionEmoji)
            ] or None
        self._reaction_choices[key] = emojis
        return emojis

    async def _call_send_reaction(
        self, input_peer: Any, message_id: int, emoji: str
    ) -> None:
        await self.client(
            SendReactionRequest(
                peer=input_peer,
                msg_id=int(message_id),
                reaction=[ReactionEmoji(emoticon=emoji)],
            )
        )

    async def _send_reaction_once(
        self, input_peer: Any, chat_id: int, message_id: int, emoji: str
    ) -> None:
        try:
            await self._call_send_reaction(input_peer, message_id, emoji)
        except ReactionInvalidError:
            allowed = await self._allowed_reactions(input_peer, chat_id)
            alternatives = [
                candidate
                for candidate in (allowed or list(DEFAULT_REACTION_EMOJIS))
                if candidate != emoji
            ]
            if not alternatives:
                raise
            await self._call_send_reaction(input_peer, message_id, alternatives[0])

    async def send_reaction(
        self,
        peer: Any,
        chat_id: int,
        message_id: int,
        emoji: str,
    ) -> None:
        target_emoji = str(emoji)

        # A stored peer (from a group sync) carries an ``access_hash`` that a
        # *different* account captured.  Telegram access hashes are per-account,
        # so that peer may be rejected.  Try it first (it is correct when it
        # belongs to this account) and fall back to a freshly resolved peer.
        stored_peer: Optional[Any] = None
        if isinstance(peer, dict):
            stored_peer = build_input_peer(peer)
        elif peer is not None:
            stored_peer = peer

        if stored_peer is not None:
            try:
                await self._send_reaction_once(
                    stored_peer, int(chat_id), int(message_id), target_emoji
                )
                return
            except FloodWaitError:
                raise
            except Exception as exc:  # noqa: BLE001 - retry with a resolved peer
                logger.debug(
                    "stored peer rejected (%s); resolving a fresh peer",
                    type(exc).__name__,
                )

        input_peer = await self._resolve_input_peer(int(chat_id))
        await self._send_reaction_once(
            input_peer, int(chat_id), int(message_id), target_emoji
        )

    async def latest_message_id(
        self, peer: Optional[Dict[str, Any]], chat_id: int
    ) -> Optional[int]:
        input_peer = build_input_peer(peer)
        if input_peer is None:
            input_peer = await self._resolve_input_peer(int(chat_id))
        messages = await self.client.get_messages(input_peer, limit=1)
        if messages:
            return int(messages[0].id)
        return None

    async def disconnect(self) -> None:
        client, self._client = self._client, None
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception as exc:  # noqa: BLE001 - best effort
            logger.debug("account client disconnect failed: %s", type(exc).__name__)
