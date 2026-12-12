"""User-facing text.  Every dynamic value is HTML-escaped."""

from __future__ import annotations

import html
from typing import Any, Dict, Iterable, List, Optional

from app.constants import AccountStatus, AuthMethod


def _h(value: Any) -> str:
    return html.escape(str(value if value is not None else "—"), quote=False)


def _username(value: Optional[str]) -> str:
    return f"@{_h(value)}" if value else "—"


def format_bytes(value: Optional[int]) -> str:
    if value is None or value < 0:
        return "unknown"
    size = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} TB"


def main_menu_text(
    *,
    accounts_online: int,
    accounts_total: int,
    groups: int,
    reactions_today: int,
    uptime: str,
) -> str:
    return (
        "🤖 <b>REACTION TAGGER MANAGER</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"👤 Accounts: <b>{accounts_online}</b> online / {accounts_total} total\n"
        f"👥 Groups: <b>{groups}</b>\n"
        f"🎯 Reactions today: <b>{reactions_today}</b>\n"
        f"⏱ Uptime: {_h(uptime)}\n\n"
        "Choose a section below. This bot is private to its owner."
    )


def accounts_text(accounts: Iterable[Dict[str, Any]], summary: Dict[str, int]) -> str:
    accounts = list(accounts)
    if not accounts:
        return (
            "👤 <b>ACCOUNTS</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "No accounts are connected yet.\n\n"
            "Use <b>ADD ACCOUNT</b> to log in with a phone number, upload a "
            "Telethon session file, or upload a ZIP of sessions."
        )
    lines = ["👤 <b>ACCOUNTS</b>", "━━━━━━━━━━━━━━━━━━", ""]
    for account in accounts[:30]:
        status = AccountStatus(account.get("status", "offline"))
        lines.append(
            f"{status.emoji} <b>{_h(account.get('label'))}</b> · "
            f"{_username(account.get('username'))} · {_h(status.label)}"
        )
    if len(accounts) > 30:
        lines.append(f"… and {len(accounts) - 30} more")
    lines.append("")
    lines.append(
        f"Online: <b>{summary.get('online', 0)}</b> / {summary.get('total', len(accounts))}"
    )
    return "\n".join(lines)


def add_account_text() -> str:
    return (
        "➕ <b>ADD ACCOUNT</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Choose how you want to connect this Telegram account.\n\n"
        "📱 <b>Phone number</b> — interactive Telegram login (OTP + optional 2FA).\n"
        "📁 <b>Session file</b> — upload one Telethon <code>.session</code> or "
        "<code>.txt</code> session.\n"
        "📦 <b>Session ZIP</b> — upload a ZIP containing multiple sessions."
    )


def phone_prompt_text() -> str:
    return (
        "📱 <b>PHONE NUMBER LOGIN</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Send your Telegram phone number in international format.\n\n"
        "Example: <code>+919876543210</code>\n\n"
        "• Include the country code.\n"
        "• Your message is deleted immediately after it is read.\n"
        "• The number is stored only in masked form after login.\n\n"
        "Send the number as your next message, or press cancel."
    )


def otp_prompt_text(
    phone_masked: str,
    *,
    code_length: Optional[int] = None,
    delivery: Optional[str] = None,
) -> str:
    length_line = (
        f"The code has <b>{int(code_length)} digits</b>."
        if code_length
        else "Enter the code exactly as shown in Telegram."
    )
    delivery_line = ""
    if delivery:
        pretty = delivery.replace("SentCodeType", "").replace("Sms", "SMS ").strip()
        delivery_line = f"Delivery: {_h(pretty)}\n"
    return (
        "━━━━━━━━━━━━━━━━━━\n"
        "📩 <b>TELEGRAM OTP VERIFICATION</b>\n\n"
        f"Phone: <code>{_h(phone_masked)}</code>\n\n"
        "Telegram verification code has been sent.\n\n"
        "Enter your OTP below.\n\n"
        "Example: <code>12345</code>\n\n"
        f"{length_line}\n"
        f"{delivery_line}"
        "Send it as a <b>single text message</b>. Leading zeros are preserved.\n"
        "━━━━━━━━━━━━━━━━━━"
    )


def password_prompt_text() -> str:
    return (
        "━━━━━━━━━━━━━━━━━━\n"
        "🔐 <b>TWO-STEP VERIFICATION</b>\n\n"
        "This account has Telegram Two-Step Verification enabled.\n\n"
        "Please enter your Telegram 2FA password.\n\n"
        "<i>Your message is deleted immediately. The password is never logged, "
        "stored or displayed.</i>\n"
        "━━━━━━━━━━━━━━━━━━"
    )


def success_text(account: Dict[str, Any]) -> str:
    status = AccountStatus(account.get("status", "offline"))
    try:
        method = AuthMethod(account.get("auth_method", "phone")).label
    except ValueError:
        method = str(account.get("auth_method", "PHONE LOGIN")).upper()
    return (
        "✅ <b>ACCOUNT CONNECTED SUCCESSFULLY</b>\n\n"
        f"Account: <b>{_h(account.get('label'))}</b>\n"
        f"Username: {_username(account.get('username'))}\n"
        f"User ID: <code>{_h(account.get('tg_user_id'))}</code>\n"
        f"Phone: <code>{_h(account.get('phone_masked'))}</code>\n"
        f"Status: <b>{_h(status.label)}</b>\n"
        f"Authentication: <b>{_h(method)}</b>"
    )


def account_detail_text(account: Dict[str, Any]) -> str:
    status = AccountStatus(account.get("status", "offline"))
    try:
        method = AuthMethod(account.get("auth_method", "phone")).label
    except ValueError:
        method = str(account.get("auth_method", "unknown")).upper()
    lines = [
        f"👤 <b>{_h(account.get('label'))}</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"Status: {status.emoji} <b>{_h(status.label)}</b>",
        f"Username: {_username(account.get('username'))}",
        f"User ID: <code>{_h(account.get('tg_user_id'))}</code>",
        f"Phone: <code>{_h(account.get('phone_masked'))}</code>",
        f"Authentication: {_h(method)}",
        f"Added: {_h(account.get('created_at'))}",
        f"Last connected: {_h(account.get('last_connected_at') or 'never')}",
        f"Session fingerprint: <code>{_h(account.get('session_fingerprint'))}</code>",
    ]
    if account.get("last_error"):
        lines.append(f"Last error: <i>{_h(account.get('last_error'))}</i>")
    return "\n".join(lines)


def delete_confirm_text(kind: str, name: str) -> str:
    return (
        f"⚠️ <b>DELETE {kind.upper()}</b>\n\n"
        f"Are you sure you want to delete <b>{_h(name)}</b>?\n\n"
        "The encrypted session will be securely removed. This cannot be undone."
    )


def session_prompt_text(max_mb: int) -> str:
    return (
        "📁 <b>UPLOAD SESSION FILE</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Send one of these as a document:\n"
        "• Telethon <code>.session</code> file\n"
        "• <code>.txt</code> containing a Telethon StringSession\n"
        "• <code>.json</code> with a <code>session</code> field\n\n"
        f"Maximum size: <b>{max_mb} MB</b>.\n"
        "The session is verified with Telegram before it is saved, encrypted "
        "and connected to the Account Manager."
    )


def zip_prompt_text(max_mb: int) -> str:
    return (
        "📦 <b>UPLOAD SESSION ZIP</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Send a ZIP archive containing <code>.session</code>, <code>.txt</code> "
        "or <code>.json</code> session files.\n\n"
        f"Maximum archive size: <b>{max_mb} MB</b>.\n"
        "Every session is verified separately. Duplicate accounts are skipped."
    )


def groups_text(groups: Iterable[Dict[str, Any]]) -> str:
    groups = list(groups)
    if not groups:
        return (
            "👥 <b>GROUPS</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "No groups are imported yet.\n\n"
            "Press <b>SYNC GROUPS FROM ACCOUNTS</b> to fetch every group and "
            "channel your accounts can see — including chats inside folders and "
            "archived chats. You can also add a single group manually."
        )
    return (
        "👥 <b>GROUPS</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"Imported groups: <b>{len(groups)}</b>\n\n"
        "Select a group to manage accounts and reactions, or press "
        "<b>SYNC GROUPS FROM ACCOUNTS</b> to refresh the list from Telegram."
    )


def sync_result_text(totals: Dict[str, Any], groups_total: int) -> str:
    return (
        "🔄 <b>GROUPS SYNCED</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        f"Accounts scanned: <b>{int(totals.get('accounts', 0))}</b>\n"
        f"Chats discovered: <b>{int(totals.get('discovered', 0))}</b>\n"
        f"New groups added: <b>{int(totals.get('added', 0))}</b>\n"
        f"Already known: <b>{int(totals.get('updated', 0))}</b>\n"
        f"Total groups now: <b>{int(groups_total)}</b>\n\n"
        "Reactions now cover every chat these accounts can see, including "
        "folders and archived chats."
    )


def sync_running_text() -> str:
    return (
        "🔄 <b>SYNCING GROUPS</b>\n\n"
        "Fetching every group and channel from your online accounts "
        "(folders and archived chats included).\n\n"
        "This can take a little while when you have many accounts. I will send "
        "another message when it is done."
    )


def group_detail_text(
    group: Dict[str, Any],
    accounts: List[Dict[str, Any]],
    settings: Dict[str, Any],
) -> str:
    assigned = ", ".join(str(a.get("label")) for a in accounts) or "none"
    enabled = "enabled" if settings.get("enabled", True) else "disabled"
    emojis = " ".join(settings.get("emojis", [])) or "—"
    probability = int(round(float(settings.get("probability", 1.0)) * 100))
    delay = float(settings.get("delay_seconds", 0))
    return (
        f"👥 <b>{_h(group.get('title'))}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"Chat ID: <code>{_h(group.get('chat_id'))}</code>\n"
        f"Username: {_username(group.get('username'))}\n"
        f"Approved: {'yes' if group.get('approved', True) else 'no'}\n\n"
        f"👤 Assigned accounts: {_h(assigned)}\n"
        f"🎯 Reactions: <b>{_h(enabled)}</b>\n"
        f"Emojis: {_h(emojis)}\n"
        f"Probability: <b>{probability}%</b>\n"
        f"Delay: <b>{delay:g}s</b>"
    )


def group_add_prompt_text() -> str:
    return (
        "➕ <b>ADD GROUP</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Send the group's public @username, a t.me link, or its numeric chat id.\n\n"
        "Examples:\n"
        "<code>@mygroup</code>\n"
        "<code>https://t.me/mygroup</code>\n"
        "<code>-1001234567890</code>\n\n"
        "The bot resolves the group through one of your online accounts and "
        "assigns that account automatically."
    )


def reactions_text(groups: Iterable[Dict[str, Any]]) -> str:
    groups = list(groups)
    if not groups:
        return (
            "🎯 <b>REACTIONS</b>\n"
            "━━━━━━━━━━━━━━━━━━\n\n"
            "No groups are imported yet.\n\n"
            "Open <b>GROUPS → SYNC GROUPS FROM ACCOUNTS</b> first, then come "
            "back here to tune per-group reactions."
        )
    return (
        "🎯 <b>REACTION SETTINGS</b>\n"
        "━━━━━━━━━━━━━━━━━━\n\n"
        "Select a group to edit its emojis, probability, delay and enabled state.\n\n"
        f"Groups: <b>{len(groups)}</b>"
    )


def reaction_settings_text(group: Dict[str, Any], settings: Dict[str, Any]) -> str:
    emojis = " ".join(settings.get("emojis", [])) or "—"
    probability = int(round(float(settings.get("probability", 1.0)) * 100))
    delay = float(settings.get("delay_seconds", 0))
    enabled = settings.get("enabled", True)
    return (
        f"🎯 <b>REACTION SETTINGS</b>\n"
        f"<b>{_h(group.get('title'))}</b>\n"
        "━━━━━━━━━━━━━━━━━━\n"
        f"Status: <b>{'ENABLED' if enabled else 'DISABLED'}</b>\n"
        f"Emojis: {_h(emojis)}\n"
        f"Probability: <b>{probability}%</b>\n"
        f"Delay: <b>{delay:g}s</b>\n\n"
        "Every new message in this group from an assigned account is considered."
    )


def emoji_prompt_text() -> str:
    return (
        "✏️ <b>EDIT EMOJIS</b>\n\n"
        "Send 1-5 emojis separated by spaces.\n"
        "Example: <code>👍 ❤️ 🔥</code>"
    )


def probability_prompt_text(current: float) -> str:
    return (
        "🎲 <b>PROBABILITY</b>\n\n"
        f"Current: <b>{int(round(current * 100))}%</b>\n\n"
        "Send a number from 0 to 100.\n"
        "Example: <code>75</code> means 75% of new messages get a reaction."
    )


def delay_prompt_text(current: float) -> str:
    return (
        "⏱ <b>DELAY</b>\n\n"
        f"Current: <b>{current:g}s</b>\n\n"
        "Send a delay from 0 to 60 seconds.\n"
        "Example: <code>3</code>"
    )


def stats_text(stats: Dict[str, Any], diagnostics: Optional[Dict[str, Any]] = None) -> str:
    reactions = stats.get("reactions", {})
    logins = stats.get("logins", {})
    activity = stats.get("activity", [])
    lines = [
        "📊 <b>STATISTICS</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"👤 Accounts: <b>{stats.get('accounts_total', 0)}</b> "
        f"({stats.get('accounts_online', 0)} online, {stats.get('accounts_error', 0)} errors)",
        f"👥 Groups: <b>{stats.get('groups', 0)}</b>",
        f"🔗 Assignments: <b>{stats.get('assignments', 0)}</b>",
        "",
        f"🎯 Reactions: <b>{reactions.get('total', 0)}</b> total · "
        f"{reactions.get('today', 0)} today",
        f"✅ Sent: {reactions.get('sent', 0)} · ❌ Failed: {reactions.get('failed', 0)}",
    ]

    failures = stats.get("reaction_failures") or []
    if failures:
        lines.append("")
        lines.append("⚠️ <b>Why reactions failed</b>")
        for item in failures[:6]:
            lines.append(
                f"• {_h(item.get('error'))} × {int(item.get('count') or 0)}"
            )

    lines.append("")
    if diagnostics:
        lines.extend(_diagnostics_lines(diagnostics))

    lines.extend(
        [
            f"🔐 Logins: {logins.get('success', 0)} success · {logins.get('failed', 0)} failed",
            f"🕒 Last successful login: {_h(logins.get('last_success') or 'never')}",
            f"⏱ Uptime: {_h(stats.get('uptime'))}",
        ]
    )
    if activity:
        lines.append("")
        lines.append("📝 <b>Recent activity</b>")
        for entry in activity[:5]:
            lines.append(
                f"• {_h(entry.get('created_at'))} — {_h(entry.get('action'))}"
            )
    return "\n".join(lines)


# Friendly labels for every reaction-pipeline counter, in display order.  The
# most actionable counters come first because the panel only shows the first 14
# non-zero ones.
_DIAG_LABELS = {
    "seen": "Messages received",
    "queued": "Matched messages",
    "sent": "Reactions sent",
    "failed": "Telegram rejected",
    "floodwait": "FloodWait pauses",
    "skip:cooldown": "Skipped · account cooling",
    "skip:chat_cooldown": "Skipped · chat cooling",
    "skip:forbidden_chat": "Skipped · cannot post",
    "skip:rate_limited": "Skipped · rate limited",
    "skip:duplicate_sender": "Skipped · same sender",
    "skip:not_human": "Skipped · bots",
    "skip:private": "Skipped · private chats",
    "skip:too_old": "Skipped · too old",
    "skip:account": "Skipped · account off",
    "skip:no_client": "Skipped · not connected",
    "skip:group_disabled": "Skipped · group disabled",
    "skip:probability": "Skipped · probability",
    "skip:channel_post": "Skipped · channel posts",
    "skip:anonymous": "Skipped · anonymous admin",
    "skip:service": "Skipped · service msgs",
    "skip:outgoing": "Skipped · own messages",
    "skip:no_sender": "Skipped · no sender",
    "skip:no_chat": "Skipped · no chat",
    "skip:no_message": "Skipped · empty message",
    "skip:via_bot": "Skipped · via-bot msgs",
    "skip:service_sender": "Skipped · service sender",
}


def _diagnostics_lines(diagnostics: Dict[str, Any]) -> List[str]:
    counters = diagnostics.get("counters") or {}
    handlers = diagnostics.get("handlers")
    lines = ["🧪 <b>Live engine</b> (since restart)"]
    if handlers is not None:
        lines.append(f"• Active handlers: <b>{int(handlers)}</b>")
    shown = 0
    for key, label in _DIAG_LABELS.items():
        value = int(counters.get(key) or 0)
        if value <= 0:
            continue
        lines.append(f"• {label}: <b>{value}</b>")
        shown += 1
        if shown >= 14:
            break
    if shown == 0:
        lines.append("• No messages processed yet.")
    return lines


def db_status_text(
    health: Dict[str, Any],
    counts: Dict[str, int],
    key_fingerprint: str,
) -> str:
    connected = bool(health.get("connected"))
    lines = [
        "🗄 <b>DATABASE STATUS</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"Status: <b>{'CONNECTED' if connected else 'DISCONNECTED'}</b>",
        f"Provider: {_h(health.get('provider'))}",
        f"Database: <code>{_h(health.get('database'))}</code>",
        f"Host: <code>{_h(health.get('host'))}</code>",
        f"Accounts Stored: <b>{counts.get('accounts', 0)}</b>",
        f"Groups Stored: <b>{counts.get('groups', 0)}</b>",
        f"Sessions Stored: <b>{counts.get('sessions', 0)}</b>",
        f"Last Database Check: {_h(health.get('checked_at'))}",
    ]
    if connected and health.get("latency_ms") is not None:
        lines.append(f"Latency: {health.get('latency_ms')} ms")
    if not connected:
        lines.append(f"Error: <code>{_h(health.get('error', 'unknown'))}</code>")
    lines.append(f"Key fingerprint: <code>{_h(key_fingerprint)}</code>")
    return "\n".join(lines)


def db_info_text(info: Dict[str, Any], key_fingerprint: str) -> str:
    counts = info.get("counts", {})
    lines = [
        "📊 <b>DATABASE INFO</b>",
        "━━━━━━━━━━━━━━━━━━",
        f"Provider: {_h(info.get('provider'))}",
        f"Database: <code>{_h(info.get('database'))}</code>",
        f"Host: <code>{_h(info.get('host'))}</code>",
        f"Server version: {_h(info.get('version', 'unknown'))}",
        f"Data size: {format_bytes(info.get('data_size'))}",
        f"Storage size: {format_bytes(info.get('storage_size'))}",
        "",
        "<b>Collections</b>",
    ]
    for name in (
        "users",
        "accounts",
        "sessions",
        "groups",
        "account_assignments",
        "reaction_settings",
        "reaction_history",
        "login_history",
        "bot_settings",
        "activity_logs",
    ):
        lines.append(f"• {name}: {counts.get(name, 0)}")
    lines.append("")
    lines.append(f"Session key fingerprint: <code>{_h(key_fingerprint)}</code>")
    lines.append(
        "<i>Backups contain encrypted sessions but never the encryption key. "
        "Keep SESSION_ENCRYPTION_KEY backed up separately.</i>"
    )
    return "\n".join(lines)


def backup_caption(counts: Dict[str, int]) -> str:
    return (
        "💾 <b>DATABASE BACKUP</b>\n\n"
        f"Accounts: {counts.get('accounts', 0)}\n"
        f"Groups: {counts.get('groups', 0)}\n"
        f"Encrypted sessions: {counts.get('sessions', 0)}\n"
        f"Reaction settings: {counts.get('reaction_settings', 0)}\n"
        f"History rows: {counts.get('reaction_history', 0) + counts.get('login_history', 0)}\n\n"
        "The encryption key is <b>not</b> included. Restoring on a new VPS "
        "requires the same SESSION_ENCRYPTION_KEY."
    )


def error_text(title: str, message: str) -> str:
    return f"❌ <b>{_h(title)}</b>\n\n{_h(message)}"


def cancelled_text() -> str:
    return "❌ Login cancelled. Temporary authentication data was cleared."


def restore_result_text(counts: Dict[str, int]) -> str:
    lines = ["✅ <b>RESTORE COMPLETE</b>", ""]
    for name, count in counts.items():
        lines.append(f"• {name}: {count}")
    lines.append("")
    lines.append("Accounts are reconnecting using the restored encrypted sessions.")
    return "\n".join(lines)
