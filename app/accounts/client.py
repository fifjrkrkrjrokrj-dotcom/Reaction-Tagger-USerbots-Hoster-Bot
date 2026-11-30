"""Resident Telethon client for one authorized account."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from telethon import TelegramClient, utils
from telethon.errors import FloodWaitError, ReactionInvalidError
from telethon.sessions import StringSession
from telethon.tl import types
from telethon.tl.functions.messages import SendReactionRequest
from telethon.tl.types import InputPeerChannel, InputPeerChat, InputPeerUser, ReactionEmoji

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
        # StringSession starts with an empty entity cache; warming up dialogs
        # populates channel/group access hashes so Telethon can resolve peers
        # and recover from update gaps across all joined chats.
        try:
            await self._client.get_dialogs(limit=100)
        except FloodWaitError:
            pass
        except Exception as exc:  # noqa: BLE001 - best-effort cache warmup
            logger.debug("dialog cache warmup skipped: %s", type(exc).__name__)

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

    async def log_to_saved(self, text: str) -> None:
        """Write a log entry to this account's own Saved Messages chat."""
        await self.client.send_message("me", text, link_preview=False)

    async def send_reaction(
        self,
        peer: Any,
        chat_id: int,
        message_id: int,
        emoji: str,
    ) -> None:
        if isinstance(peer, dict):
            input_peer = build_input_peer(peer)
        elif peer is not None:
            input_peer = peer
        else:
            input_peer = None
        if input_peer is None:
            try:
                input_peer = await self.client.get_input_entity(int(chat_id))
            except ValueError:
                await self.client.get_dialogs(limit=50)
                input_peer = await self.client.get_input_entity(int(chat_id))

        candidates = [str(emoji)] + [
            fallback for fallback in DEFAULT_REACTION_EMOJIS if fallback != str(emoji)
        ]
        last_exc: Optional[BaseException] = None
        for candidate in candidates:
            try:
                await self.client(
                    SendReactionRequest(
                        peer=input_peer,
                        msg_id=int(message_id),
                        reaction=[ReactionEmoji(emoticon=candidate)],
                    )
                )
                return
            except ReactionInvalidError as exc:
                last_exc = exc
                continue
        if last_exc is not None:
            raise last_exc

    async def latest_message_id(
        self, peer: Optional[Dict[str, Any]], chat_id: int
    ) -> Optional[int]:
        input_peer = build_input_peer(peer)
        if input_peer is None:
            input_peer = await self.client.get_input_entity(int(chat_id))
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
