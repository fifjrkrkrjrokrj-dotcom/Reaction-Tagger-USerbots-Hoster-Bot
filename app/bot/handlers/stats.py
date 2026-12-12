"""Statistics dashboard."""

from __future__ import annotations

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from app.bot import keyboards, texts
from app.bot.handlers.utils import edit_or_send, safe_answer
from app.context import AppContext

router = Router(name="stats")


@router.callback_query(F.data.in_({"menu:stats", "stats:refresh"}))
async def show_stats(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    stats = await ctx.stats.dashboard(int(callback.from_user.id))
    diagnostics = ctx.engine.diagnostics()
    await edit_or_send(
        callback.message,
        texts.stats_text(stats, diagnostics),
        keyboards.stats_menu(),
    )
    await safe_answer(callback)
