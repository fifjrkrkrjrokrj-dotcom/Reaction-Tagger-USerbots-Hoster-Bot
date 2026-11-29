"""Shared handler helpers."""

from __future__ import annotations

import logging
from typing import Any, Optional

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.bot import keyboards, texts
from app.context import AppContext

logger = logging.getLogger(__name__)


async def delete_silently(message: Optional[Message]) -> None:
    """Delete a user message that may contain a phone number, OTP or password."""
    if message is None:
        return
    try:
        await message.delete()
    except Exception:  # noqa: BLE001 - deletion is best effort
        logger.debug("could not delete sensitive message")


async def edit_or_send(
    message: Optional[Message],
    text: str,
    keyboard: Optional[InlineKeyboardMarkup] = None,
    *,
    bot=None,
    chat_id: Optional[int] = None,
) -> None:
    if message is not None:
        try:
            await message.edit_text(text, reply_markup=keyboard)
            return
        except TelegramBadRequest:
            pass
        except Exception as exc:  # noqa: BLE001
            logger.debug("edit failed: %s", type(exc).__name__)
        try:
            await message.answer(text, reply_markup=keyboard)
            return
        except Exception as exc:  # noqa: BLE001
            logger.debug("answer failed: %s", type(exc).__name__)
    if bot is not None and chat_id is not None:
        await bot.send_message(chat_id, text, reply_markup=keyboard)


async def safe_answer(callback: CallbackQuery, text: str = "", *, alert: bool = False) -> None:
    try:
        await callback.answer(text, show_alert=alert)
    except Exception:  # noqa: BLE001
        pass


async def refresh_engine(ctx: AppContext) -> None:
    """Rebuild reaction handlers without failing the user-facing operation."""
    try:
        await ctx.engine.refresh()
    except Exception as exc:  # noqa: BLE001 - UI must survive engine issues
        logger.warning("reaction engine refresh failed: %s", type(exc).__name__)


async def main_view(ctx: AppContext, owner_id: int) -> tuple[str, InlineKeyboardMarkup]:
    stats = await ctx.stats.dashboard(owner_id)
    text = texts.main_menu_text(
        accounts_online=stats["accounts_online"],
        accounts_total=stats["accounts_total"],
        groups=stats["groups"],
        reactions_today=stats["reactions"]["today"],
        uptime=stats["uptime"],
    )
    return text, keyboards.main_menu()


async def accounts_view(
    ctx: AppContext, owner_id: int
) -> tuple[str, InlineKeyboardMarkup]:
    accounts = await ctx.accounts.list_accounts(owner_id)
    summary = await ctx.accounts.summary(owner_id)
    return texts.accounts_text(accounts, summary), keyboards.accounts_menu(accounts)


async def send_error(
    message: Optional[Message],
    title: str,
    detail: str,
    keyboard: Optional[InlineKeyboardMarkup] = None,
    *,
    bot=None,
    chat_id: Optional[int] = None,
) -> None:
    await edit_or_send(
        message,
        texts.error_text(title, detail),
        keyboard,
        bot=bot,
        chat_id=chat_id,
    )
