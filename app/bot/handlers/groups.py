"""Group management handlers."""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from app.bot import keyboards, texts
from app.bot.handlers.utils import (
    delete_silently,
    edit_or_send,
    refresh_engine,
    safe_answer,
    send_error,
)
from app.bot.states import GroupFlow
from app.context import AppContext
from app.services.groups import GroupError

logger = logging.getLogger(__name__)

router = Router(name="groups")


async def group_view(
    ctx: AppContext, owner_id: int, group_id: str
) -> Optional[Tuple[Dict[str, Any], str, InlineKeyboardMarkup]]:
    group = await ctx.groups.get(owner_id, group_id)
    if group is None:
        return None
    accounts = await ctx.groups.accounts_for_group(owner_id, group_id)
    settings = await ctx.reactions.settings(owner_id, group_id)
    return (
        group,
        texts.group_detail_text(group, accounts, settings),
        keyboards.group_detail(group_id),
    )


async def render_groups(callback: CallbackQuery, ctx: AppContext, page: int = 0) -> None:
    owner_id = int(callback.from_user.id)
    groups = await ctx.groups.list(owner_id)
    await edit_or_send(
        callback.message,
        texts.groups_text(groups),
        keyboards.groups_menu(groups, page),
    )


@router.callback_query(F.data == "menu:groups")
async def show_groups(callback: CallbackQuery, ctx: AppContext) -> None:
    await render_groups(callback, ctx, 0)
    await safe_answer(callback)


@router.callback_query(F.data.startswith("grp:page:"))
async def page_groups(callback: CallbackQuery, ctx: AppContext) -> None:
    try:
        page = int(callback.data.split(":", 2)[2])
    except (IndexError, ValueError):
        page = 0
    await render_groups(callback, ctx, page)
    await safe_answer(callback)


@router.callback_query(F.data == "grp:noop")
async def noop_groups(callback: CallbackQuery) -> None:
    await safe_answer(callback)


@router.callback_query(F.data == "grp:sync")
async def sync_groups(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    owner_id = int(callback.from_user.id)
    await edit_or_send(callback.message, texts.sync_running_text(), None)
    await safe_answer(callback, "Sync started…")
    try:
        totals = await ctx.groups.sync_all_accounts(owner_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("group sync failed: %s", type(exc).__name__)
        groups = await ctx.groups.list(owner_id)
        await send_error(
            callback.message,
            "Sync failed",
            "Could not fetch groups from Telegram. Make sure your accounts are "
            "online and try again.",
            keyboards.groups_menu(groups),
        )
        return
    await refresh_engine(ctx)
    groups = await ctx.groups.list(owner_id)
    await edit_or_send(
        callback.message,
        texts.sync_result_text(totals, len(groups)),
        keyboards.groups_menu(groups),
    )


@router.callback_query(F.data == "grp:add")
async def ask_group(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(GroupFlow.add)
    await edit_or_send(
        callback.message, texts.group_add_prompt_text(), keyboards.group_add_prompt()
    )
    await safe_answer(callback)


@router.message(StateFilter(GroupFlow.add))
async def receive_group(message: Message, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(message.from_user.id)
    raw = message.text or ""
    if not raw.strip():
        await send_error(
            message,
            "Group required",
            "Send a group @username, t.me link or numeric chat id.",
            keyboards.group_add_prompt(),
        )
        return
    try:
        group = await ctx.groups.add(owner_id, raw)
    except GroupError as exc:
        await send_error(message, "Could not add group", str(exc), keyboards.group_add_prompt())
        return
    except Exception as exc:  # noqa: BLE001
        logger.warning("group add failed: %s", type(exc).__name__)
        await send_error(
            message,
            "Could not add group",
            "Telegram rejected the group. Check that the account is a member.",
            keyboards.group_add_prompt(),
        )
        return

    await delete_silently(message)
    await state.clear()
    await refresh_engine(ctx)
    view = await group_view(ctx, owner_id, str(group["_id"]))
    if view:
        _, text, keyboard = view
        await message.answer(text, reply_markup=keyboard)


@router.callback_query(F.data.startswith("grp:view:"))
async def view_group(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    owner_id = int(callback.from_user.id)
    group_id = callback.data.split(":", 2)[2]
    view = await group_view(ctx, owner_id, group_id)
    if view is None:
        await safe_answer(callback, "Group not found.", alert=True)
        return
    _, text, keyboard = view
    await edit_or_send(callback.message, text, keyboard)
    await safe_answer(callback)


@router.callback_query(F.data.startswith("grp:assignall:"))
async def assign_all(callback: CallbackQuery, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    group_id = callback.data.split(":", 2)[2]
    try:
        count = await ctx.groups.assign_all_accounts(owner_id, group_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("assign all failed: %s", type(exc).__name__)
        await safe_answer(callback, "Could not assign accounts.", alert=True)
        return
    await refresh_engine(ctx)
    view = await group_view(ctx, owner_id, group_id)
    if view:
        _, text, keyboard = view
        await edit_or_send(callback.message, text, keyboard)
    await safe_answer(callback, f"Assigned {count} accounts.")


@router.callback_query(F.data.startswith("grp:del:"))
async def confirm_group_delete(callback: CallbackQuery, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    group_id = callback.data.split(":", 2)[2]
    group = await ctx.groups.get(owner_id, group_id)
    if group is None:
        await safe_answer(callback, "Group not found.", alert=True)
        return
    await edit_or_send(
        callback.message,
        texts.delete_confirm_text("group", str(group.get("title"))),
        keyboards.confirm_delete("grp", group_id),
    )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("grp:delok:"))
async def delete_group(callback: CallbackQuery, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    group_id = callback.data.split(":", 2)[2]
    deleted = await ctx.groups.remove(owner_id, group_id)
    await refresh_engine(ctx)
    groups = await ctx.groups.list(owner_id)
    await edit_or_send(
        callback.message, texts.groups_text(groups), keyboards.groups_menu(groups)
    )
    await safe_answer(callback, "Group removed." if deleted else "Group not found.")
