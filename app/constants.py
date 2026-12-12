"""Shared enums, collection names and limits."""

from __future__ import annotations

from enum import Enum


class AccountStatus(str, Enum):
    ONLINE = "online"
    OFFLINE = "offline"
    CONNECTING = "connecting"
    ERROR = "error"
    SESSION_ERROR = "session_error"
    DISABLED = "disabled"

    @property
    def emoji(self) -> str:
        return {
            AccountStatus.ONLINE: "🟢",
            AccountStatus.OFFLINE: "⚪",
            AccountStatus.CONNECTING: "🟡",
            AccountStatus.ERROR: "🔴",
            AccountStatus.SESSION_ERROR: "🔒",
            AccountStatus.DISABLED: "⛔",
        }[self]

    @property
    def label(self) -> str:
        return {
            AccountStatus.ONLINE: "ONLINE",
            AccountStatus.OFFLINE: "OFFLINE",
            AccountStatus.CONNECTING: "CONNECTING",
            AccountStatus.ERROR: "ERROR",
            AccountStatus.SESSION_ERROR: "SESSION ERROR",
            AccountStatus.DISABLED: "DISABLED",
        }[self]


class AuthMethod(str, Enum):
    PHONE = "phone"
    SESSION = "session"
    ZIP = "zip"

    @property
    def label(self) -> str:
        return {
            AuthMethod.PHONE: "PHONE LOGIN",
            AuthMethod.SESSION: "SESSION FILE",
            AuthMethod.ZIP: "SESSION ZIP",
        }[self]


class LoginStatus(str, Enum):
    SUCCESS = "success"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    DUPLICATE = "duplicate"


class AuthState(str, Enum):
    IDLE = "idle"
    AWAITING_PHONE = "awaiting_phone"
    AWAITING_CODE = "awaiting_code"
    AWAITING_PASSWORD = "awaiting_password"
    AUTHORIZED = "authorized"
    FAILED = "failed"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


COLL_USERS = "users"
COLL_ACCOUNTS = "accounts"
COLL_SESSIONS = "sessions"
COLL_GROUPS = "groups"
COLL_ASSIGNMENTS = "account_assignments"
COLL_REACTION_SETTINGS = "reaction_settings"
COLL_REACTION_HISTORY = "reaction_history"
COLL_LOGIN_HISTORY = "login_history"
COLL_BOT_SETTINGS = "bot_settings"
COLL_ACTIVITY_LOGS = "activity_logs"
COLL_FSM = "fsm_states"

# Collections included in a backup, in restore order.
BACKUP_COLLECTIONS = (
    COLL_USERS,
    COLL_ACCOUNTS,
    COLL_SESSIONS,
    COLL_GROUPS,
    COLL_ASSIGNMENTS,
    COLL_REACTION_SETTINGS,
    COLL_REACTION_HISTORY,
    COLL_LOGIN_HISTORY,
    COLL_BOT_SETTINGS,
    COLL_ACTIVITY_LOGS,
)

DEFAULT_REACTION_EMOJIS = ("👍", "❤️", "🔥", "😂", "🎉")

# Groups/reactions menus page size.  A synced account can expose hundreds of
# chats and Telegram rejects keyboards with too many buttons, so both menus are
# paginated instead of listing every group at once.
GROUP_PAGE_SIZE = 12

MAX_ACCOUNT_LABEL_DIGITS = 2
ACCOUNT_LABEL_PREFIX = "Account "
