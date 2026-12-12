"""Inline keyboards for the owner dashboard."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from app.constants import GROUP_PAGE_SIZE, AccountStatus


def _button(text: str, callback: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback)


def _paginate(total: int, page: int) -> tuple[int, int]:
    """Clamp ``page`` and return ``(page, page_count)`` for a list of ``total``."""
    page_count = max(1, (total + GROUP_PAGE_SIZE - 1) // GROUP_PAGE_SIZE)
    page = max(0, min(int(page), page_count - 1))
    return page, page_count


def _pager_row(
    builder: InlineKeyboardBuilder, prefix: str, page: int, page_count: int
) -> None:
    if page_count <= 1:
        return
    row: List[InlineKeyboardButton] = []
    if page > 0:
        row.append(_button("⬅️ PREV", f"{prefix}:page:{page - 1}"))
    row.append(_button(f"{page + 1}/{page_count}", f"{prefix}:noop"))
    if page + 1 < page_count:
        row.append(_button("NEXT ➡️", f"{prefix}:page:{page + 1}"))
    builder.row(*row)


def main_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        _button("👤 ACCOUNTS", "menu:accounts"),
        _button("👥 GROUPS", "menu:groups"),
    )
    builder.row(
        _button("🎯 REACTIONS", "menu:reactions"),
        _button("📊 STATISTICS", "menu:stats"),
    )
    builder.row(_button("🗄 DATABASE", "menu:db"))
    return builder.as_markup()


def accounts_menu(accounts: Iterable[Dict[str, Any]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for account in accounts:
        status = AccountStatus(account.get("status", "offline"))
        username = account.get("username")
        suffix = f" · @{username}" if username else ""
        builder.row(
            _button(
                f"{status.emoji} {account.get('label', 'Account')}{suffix}",
                f"acc:view:{account['_id']}",
            )
        )
    builder.row(_button("🔄 RECONNECT ALL", "acc:reconnectall"))
    builder.row(_button("➕ ADD ACCOUNT", "acc:add"))
    builder.row(_button("⬅️ MAIN MENU", "menu:home"))
    return builder.as_markup()


def add_account_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("📱 LOGIN WITH PHONE NUMBER", "acc:phone"))
    builder.row(_button("📁 UPLOAD SESSION FILE", "acc:session"))
    builder.row(_button("📦 UPLOAD SESSION ZIP", "acc:zip"))
    builder.row(_button("❌ CANCEL", "menu:accounts"))
    return builder.as_markup()


def phone_prompt() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("❌ CANCEL LOGIN", "auth:cancel"))
    return builder.as_markup()


def otp_prompt(login_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("🔄 RESEND CODE", f"auth:resend:{login_id}"))
    builder.row(_button("❌ CANCEL LOGIN", f"auth:cancel:{login_id}"))
    return builder.as_markup()


def password_prompt(login_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("❌ CANCEL LOGIN", f"auth:cancel:{login_id}"))
    return builder.as_markup()


def login_failed(login_id: str | None = None) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("🔁 TRY AGAIN", "acc:phone"))
    if login_id:
        builder.row(_button("❌ CANCEL LOGIN", f"auth:cancel:{login_id}"))
    builder.row(_button("⬅️ ACCOUNTS", "menu:accounts"))
    return builder.as_markup()


def success(account_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("👤 VIEW ACCOUNT", f"acc:view:{account_id}"))
    builder.row(_button("➕ ADD ANOTHER ACCOUNT", "acc:add"))
    builder.row(_button("🏠 MAIN MENU", "menu:home"))
    return builder.as_markup()


def account_detail(account_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("🔄 RECONNECT", f"acc:reconnect:{account_id}"))
    builder.row(_button("🗑 REMOVE ACCOUNT", f"acc:del:{account_id}"))
    builder.row(_button("⬅️ ACCOUNTS", "menu:accounts"))
    return builder.as_markup()


def confirm_delete(kind: str, item_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        _button("✅ YES, DELETE", f"{kind}:delok:{item_id}"),
        _button("❌ CANCEL", f"{kind}:view:{item_id}"),
    )
    return builder.as_markup()


def upload_prompt(kind: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("❌ CANCEL", "acc:add" if kind in {"session", "zip"} else "menu:home"))
    return builder.as_markup()


def groups_menu(groups: Iterable[Dict[str, Any]], page: int = 0) -> InlineKeyboardMarkup:
    groups = list(groups)
    page, page_count = _paginate(len(groups), page)
    start = page * GROUP_PAGE_SIZE
    builder = InlineKeyboardBuilder()
    for group in groups[start : start + GROUP_PAGE_SIZE]:
        title = str(group.get("title") or "Group")[:48]
        builder.row(_button(f"👥 {title}", f"grp:view:{group['_id']}"))
    _pager_row(builder, "grp", page, page_count)
    builder.row(_button("🔄 SYNC GROUPS FROM ACCOUNTS", "grp:sync"))
    builder.row(_button("➕ ADD GROUP", "grp:add"))
    builder.row(_button("⬅️ MAIN MENU", "menu:home"))
    return builder.as_markup()


def group_detail(group_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("👥 ASSIGN ALL ACCOUNTS", f"grp:assignall:{group_id}"))
    builder.row(_button("🎯 REACTION SETTINGS", f"rxn:view:{group_id}"))
    builder.row(_button("🗑 REMOVE GROUP", f"grp:del:{group_id}"))
    builder.row(_button("⬅️ GROUPS", "menu:groups"))
    return builder.as_markup()


def group_add_prompt() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("❌ CANCEL", "menu:groups"))
    return builder.as_markup()


def reactions_menu(
    groups: Iterable[Dict[str, Any]],
    settings: Dict[str, Dict[str, Any]],
    page: int = 0,
) -> InlineKeyboardMarkup:
    groups = list(groups)
    page, page_count = _paginate(len(groups), page)
    start = page * GROUP_PAGE_SIZE
    builder = InlineKeyboardBuilder()
    for group in groups[start : start + GROUP_PAGE_SIZE]:
        group_id = str(group["_id"])
        setting = settings.get(group_id, {})
        enabled = setting.get("enabled", True)
        mark = "🟢" if enabled else "⚪"
        title = str(group.get("title") or "Group")[:46]
        builder.row(_button(f"{mark} {title}", f"rxn:view:{group_id}"))
    _pager_row(builder, "rxn", page, page_count)
    builder.row(_button("⬅️ MAIN MENU", "menu:home"))
    return builder.as_markup()


def reaction_settings(group_id: str, enabled: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        _button("✏️ EDIT EMOJIS", f"rxn:emojis:{group_id}"),
        _button("🎲 PROBABILITY", f"rxn:prob:{group_id}"),
    )
    builder.row(
        _button("⏱ DELAY", f"rxn:delay:{group_id}"),
        _button("⛔ DISABLE" if enabled else "✅ ENABLE", f"rxn:toggle:{group_id}"),
    )
    builder.row(_button("🧪 TEST REACTION", f"rxn:test:{group_id}"))
    builder.row(_button("⬅️ BACK", f"grp:view:{group_id}"))
    return builder.as_markup()


def reaction_input(group_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("❌ CANCEL", f"rxn:view:{group_id}"))
    return builder.as_markup()


def stats_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("🔄 REFRESH", "stats:refresh"))
    builder.row(_button("⬅️ MAIN MENU", "menu:home"))
    return builder.as_markup()


def database_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        _button("🔄 CHECK CONNECTION", "db:check"),
        _button("📊 DATABASE INFO", "db:info"),
    )
    builder.row(_button("💾 BACKUP DATABASE", "db:backup"))
    builder.row(_button("📥 RESTORE DATABASE", "db:restore"))
    builder.row(_button("⬅️ MAIN MENU", "menu:home"))
    return builder.as_markup()


def database_info_menu() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("💾 BACKUP DATABASE", "db:backup"))
    builder.row(_button("⬅️ DATABASE", "menu:db"))
    return builder.as_markup()


def restore_confirm() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(
        _button("✅ YES, UPLOAD BACKUP", "db:restore_confirm"),
        _button("❌ CANCEL", "menu:db"),
    )
    return builder.as_markup()


def restore_prompt() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.row(_button("❌ CANCEL", "menu:db"))
    return builder.as_markup()
