"""Owner-only access control."""

from __future__ import annotations

import logging
from typing import Any, Awaitable, Callable, Dict

from aiogram import BaseMiddleware
from aiogram.enums import ChatType
from aiogram.types import CallbackQuery, Message, TelegramObject

logger = logging.getLogger(__name__)


class OwnerOnlyMiddleware(BaseMiddleware):
    """Reject every update that does not come from the configured owner.

    This is the first middleware in the chain, so unauthorised users cannot
    reach any handler, state or database operation.  Group chats are rejected
    even for the owner: OTPs and 2FA passwords must stay in private chat.
    """

    def __init__(self, owner_id: int) -> None:
        self._owner_id = int(owner_id)

    async def __call__(
        self,
        handler: Callable[[TelegramObject, Dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: Dict[str, Any],
    ) -> Any:
        user = data.get("event_from_user")
        if user is None or int(user.id) != self._owner_id:
            if isinstance(event, CallbackQuery):
                await event.answer("⛔ Not authorized.", show_alert=True)
            elif isinstance(event, Message):
                logger.warning("blocked non-owner update from user %s", getattr(user, "id", "?"))
            return None

        chat = data.get("event_chat")
        if isinstance(event, Message):
            if chat is None or chat.type != ChatType.PRIVATE:
                await event.answer(
                    "🔒 For security, account login and management work only in "
                    "a private chat with this bot."
                )
                return None
        elif isinstance(event, CallbackQuery):
            message = event.message
            if message is not None and getattr(message.chat, "type", None) != ChatType.PRIVATE:
                await event.answer(
                    "🔒 This bot only works in a private chat.", show_alert=True
                )
                return None

        return await handler(event, data)
