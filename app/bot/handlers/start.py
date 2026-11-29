"""Start, help and cancel commands."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message
from aiogram.fsm.context import FSMContext

from app.bot.handlers.utils import edit_or_send, main_view, safe_answer
from app.context import AppContext

router = Router(name="start")


async def _cancel_pending(state: FSMContext, ctx: AppContext, owner_id: int) -> None:
    # Cancel every pending login for this owner, even if the FSM data was lost
    # between receiving the code and the next update.
    await ctx.auth.cancel_all(owner_id, reason="USER_CANCELLED")
    await state.clear()


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(message.from_user.id)
    await _cancel_pending(state, ctx, owner_id)
    try:
        await ctx.repos.users.touch(
            owner_id,
            username=message.from_user.username,
            first_name=message.from_user.first_name,
            last_name=message.from_user.last_name,
            is_owner=True,
        )
    except Exception:  # noqa: BLE001 - /start must still work
        pass
    text, keyboard = await main_view(ctx, owner_id)
    await message.answer(text, reply_markup=keyboard)


@router.message(Command("help"))
async def cmd_help(message: Message, ctx: AppContext) -> None:
    await message.answer(
        "🤖 <b>REACTION TAGGER MANAGER</b>\n\n"
        "/start — open the dashboard\n"
        "/cancel — cancel the current input or login\n"
        "/help — this message\n\n"
        "All account login and management happens in this private chat only.",
    )


@router.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(message.from_user.id)
    await _cancel_pending(state, ctx, owner_id)
    text, keyboard = await main_view(ctx, owner_id)
    await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data == "menu:home")
async def menu_home(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    await ctx.auth.cancel_all(owner_id, reason="NAVIGATION")
    await state.clear()
    text, keyboard = await main_view(ctx, owner_id)
    await edit_or_send(callback.message, text, keyboard)
    await safe_answer(callback)
