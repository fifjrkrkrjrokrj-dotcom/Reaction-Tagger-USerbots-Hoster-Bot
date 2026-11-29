"""Last-resort handlers."""

from __future__ import annotations

from aiogram import Router
from aiogram.types import CallbackQuery, Message

from app.bot import keyboards

router = Router(name="fallback")


@router.message()
async def unknown_message(message: Message) -> None:
    await message.answer(
        "I did not understand that. Use /start to open the dashboard, or "
        "/cancel to cancel the current input.",
        reply_markup=keyboards.main_menu(),
    )


@router.callback_query()
async def stale_callback(callback: CallbackQuery) -> None:
    try:
        await callback.answer("This button is no longer active. Use /start.", show_alert=True)
    except Exception:  # noqa: BLE001
        pass
