"""Reaction settings handlers and manual test reaction."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import keyboards, texts
from app.bot.handlers.utils import (
    delete_silently,
    edit_or_send,
    safe_answer,
    send_error,
)
from app.bot.states import ReactionFlow
from app.context import AppContext
from app.services.reactions import ReactionError, parse_emojis

logger = logging.getLogger(__name__)

router = Router(name="reactions")


async def _settings_view(
    ctx: AppContext, owner_id: int, group_id: str
) -> Optional[tuple[Dict[str, Any], str, Any]]:
    group = await ctx.groups.get(owner_id, group_id)
    if group is None:
        return None
    settings = await ctx.reactions.settings(owner_id, group_id)
    return (
        group,
        texts.reaction_settings_text(group, settings),
        keyboards.reaction_settings(group_id, bool(settings.get("enabled", True))),
    )


async def render_reactions(callback: CallbackQuery, ctx: AppContext, page: int = 0) -> None:
    owner_id = int(callback.from_user.id)
    groups = await ctx.groups.list(owner_id)
    settings: Dict[str, Dict[str, Any]] = {}
    for group in groups:
        settings[str(group["_id"])] = await ctx.reactions.settings(
            owner_id, str(group["_id"])
        )
    await edit_or_send(
        callback.message,
        texts.reactions_text(groups),
        keyboards.reactions_menu(groups, settings, page),
    )


@router.callback_query(F.data == "menu:reactions")
async def show_reactions(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    await render_reactions(callback, ctx, 0)
    await safe_answer(callback)


@router.callback_query(F.data.startswith("rxn:page:"))
async def page_reactions(callback: CallbackQuery, ctx: AppContext) -> None:
    try:
        page = int(callback.data.split(":", 2)[2])
    except (IndexError, ValueError):
        page = 0
    await render_reactions(callback, ctx, page)
    await safe_answer(callback)


@router.callback_query(F.data == "rxn:noop")
async def noop_reactions(callback: CallbackQuery) -> None:
    await safe_answer(callback)


@router.callback_query(F.data.startswith("rxn:view:"))
async def view_settings(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    owner_id = int(callback.from_user.id)
    group_id = callback.data.split(":", 2)[2]
    view = await _settings_view(ctx, owner_id, group_id)
    if view is None:
        await safe_answer(callback, "Group not found.", alert=True)
        return
    _, text, keyboard = view
    await edit_or_send(callback.message, text, keyboard)
    await safe_answer(callback)


@router.callback_query(F.data.startswith("rxn:emojis:"))
async def ask_emojis(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    group_id = callback.data.split(":", 2)[2]
    await state.clear()
    await state.set_state(ReactionFlow.emojis)
    await state.update_data(group_id=group_id)
    await edit_or_send(
        callback.message, texts.emoji_prompt_text(), keyboards.reaction_input(group_id)
    )
    await safe_answer(callback)


@router.message(StateFilter(ReactionFlow.emojis))
async def receive_emojis(message: Message, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(message.from_user.id)
    data = await state.get_data()
    group_id = str(data.get("group_id") or "")
    if not group_id:
        await state.clear()
        return
    try:
        emojis = parse_emojis(message.text or "")
        await ctx.reactions.update_settings(owner_id, group_id, emojis=emojis)
    except ReactionError as exc:
        await send_error(
            message, "Invalid emojis", str(exc), keyboards.reaction_input(group_id)
        )
        return
    await delete_silently(message)
    await state.clear()
    view = await _settings_view(ctx, owner_id, group_id)
    if view:
        _, text, keyboard = view
        await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data.startswith("rxn:prob:"))
async def ask_probability(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    group_id = callback.data.split(":", 2)[2]
    settings = await ctx.reactions.settings(owner_id, group_id)
    await state.clear()
    await state.set_state(ReactionFlow.probability)
    await state.update_data(group_id=group_id)
    await edit_or_send(
        callback.message,
        texts.probability_prompt_text(float(settings.get("probability", 1.0))),
        keyboards.reaction_input(group_id),
    )
    await safe_answer(callback)


@router.message(StateFilter(ReactionFlow.probability))
async def receive_probability(message: Message, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(message.from_user.id)
    data = await state.get_data()
    group_id = str(data.get("group_id") or "")
    if not group_id:
        await state.clear()
        return
    raw = (message.text or "").strip().replace("%", "")
    try:
        value = float(raw)
        if "." in raw and value <= 1.0:
            probability = value
        else:
            probability = value / 100.0
        if not 0.0 <= probability <= 1.0:
            raise ValueError
    except (TypeError, ValueError):
        await send_error(
            message,
            "Invalid probability",
            "Send a number from 0 to 100, for example 75.",
            keyboards.reaction_input(group_id),
        )
        return
    await ctx.reactions.update_settings(owner_id, group_id, probability=probability)
    await delete_silently(message)
    await state.clear()
    view = await _settings_view(ctx, owner_id, group_id)
    if view:
        _, text, keyboard = view
        await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data.startswith("rxn:delay:"))
async def ask_delay(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    group_id = callback.data.split(":", 2)[2]
    settings = await ctx.reactions.settings(owner_id, group_id)
    await state.clear()
    await state.set_state(ReactionFlow.delay)
    await state.update_data(group_id=group_id)
    await edit_or_send(
        callback.message,
        texts.delay_prompt_text(float(settings.get("delay_seconds", 0))),
        keyboards.reaction_input(group_id),
    )
    await safe_answer(callback)


@router.message(StateFilter(ReactionFlow.delay))
async def receive_delay(message: Message, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(message.from_user.id)
    data = await state.get_data()
    group_id = str(data.get("group_id") or "")
    if not group_id:
        await state.clear()
        return
    try:
        delay = float((message.text or "").strip())
        if not 0.0 <= delay <= 60.0:
            raise ValueError
    except (TypeError, ValueError):
        await send_error(
            message,
            "Invalid delay",
            "Send a number from 0 to 60 seconds.",
            keyboards.reaction_input(group_id),
        )
        return
    await ctx.reactions.update_settings(owner_id, group_id, delay_seconds=delay)
    await delete_silently(message)
    await state.clear()
    view = await _settings_view(ctx, owner_id, group_id)
    if view:
        _, text, keyboard = view
        await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data.startswith("rxn:toggle:"))
async def toggle_reactions(callback: CallbackQuery, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    group_id = callback.data.split(":", 2)[2]
    settings = await ctx.reactions.settings(owner_id, group_id)
    await ctx.reactions.update_settings(
        owner_id, group_id, enabled=not bool(settings.get("enabled", True))
    )
    view = await _settings_view(ctx, owner_id, group_id)
    if view:
        _, text, keyboard = view
        await edit_or_send(callback.message, text, keyboard)
    await safe_answer(callback, "Reactions updated.")


@router.callback_query(F.data.startswith("rxn:test:"))
async def test_reaction(callback: CallbackQuery, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    group_id = callback.data.split(":", 2)[2]
    accounts = await ctx.groups.accounts_for_group(owner_id, group_id)
    chosen = None
    for account in accounts:
        if ctx.accounts.get_runtime(str(account["_id"])) is not None:
            chosen = account
            break
    if chosen is None:
        await safe_answer(
            callback,
            "No assigned account is online. Reconnect an account first.",
            alert=True,
        )
        return
    try:
        result = await ctx.reactions.react_now(owner_id, group_id, str(chosen["_id"]))
    except ReactionError as exc:
        await safe_answer(callback, str(exc), alert=True)
        return
    except Exception as exc:  # noqa: BLE001
        logger.warning("test reaction failed: %s", type(exc).__name__)
        await safe_answer(callback, "Could not send the test reaction.", alert=True)
        return
    await safe_answer(
        callback,
        f"Sent {result['emoji']} to message {result['message_id']}.",
        alert=True,
    )
