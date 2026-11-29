"""Translate Telegram / network exceptions into safe, actionable outcomes.

Only exception class names and validated RPC identifiers are used.  Raw
exception strings can contain request details, so they are never surfaced.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Optional

from telethon.errors import (
    ApiIdInvalidError,
    ApiIdPublishedFloodError,
    AuthKeyUnregisteredError,
    AuthRestartError,
    FloodWaitError,
    PasswordEmptyError,
    PasswordHashInvalidError,
    PhoneCodeEmptyError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberBannedError,
    PhoneNumberFloodError,
    PhoneNumberInvalidError,
    PhoneNumberUnoccupiedError,
    RPCError,
    RpcCallFailError,
    SendCodeUnavailableError,
    ServerError,
    SessionExpiredError,
    SessionPasswordNeededError,
    SessionRevokedError,
    TimedOutError,
)

from app.auth.gateway import NotAuthorizedError
from app.auth.states import AuthOutcome

_SAFE_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


@dataclass(frozen=True)
class AuthFailure:
    outcome: AuthOutcome
    code: str
    message: str
    retry_after: Optional[int] = None
    fatal: bool = False
    count_code_attempt: bool = False
    count_password_attempt: bool = False


def _snake(name: str) -> str:
    name = re.sub(r"Error$", "", str(name or ""))
    name = re.sub(r"(?<!^)(?=[A-Z])", "_", name)
    return name.upper()


def safe_code(exc: BaseException) -> str:
    code = _snake(type(exc).__name__)
    return code if _SAFE_CODE_RE.match(code) else "UNKNOWN"


def _message_for(code: str, retry_after: Optional[int]) -> str:
    if code in {"PHONE_NUMBER_INVALID", "PHONE_NUMBER_EMPTY"}:
        return (
            "Telegram rejected this phone number. Include the country code, "
            "for example +919876543210."
        )
    if code == "PHONE_NUMBER_UNOCCUPIED":
        return "No Telegram account is registered with this number."
    if code == "PHONE_NUMBER_BANNED":
        return "Telegram has banned this phone number, so it cannot be used."
    if code == "PHONE_CODE_INVALID":
        return "That verification code is not correct."
    if code == "PHONE_CODE_EMPTY":
        return "The verification code was empty."
    if code in {"PHONE_CODE_EXPIRED", "PHONE_HASH_EXPIRED"}:
        return "The verification code has expired. Start the login again to get a new code."
    if code == "PASSWORD_HASH_INVALID":
        return "That two-step verification password is not correct."
    if code == "PASSWORD_EMPTY":
        return "The two-step verification password cannot be empty."
    if code in {
        "AUTH_KEY_UNREGISTERED",
        "SESSION_EXPIRED",
        "SESSION_REVOKED",
        "NOT_AUTHORIZED",
    }:
        return "This Telegram session is no longer valid. Start the login again."
    if code in {"API_ID_INVALID", "API_HASH_INVALID", "API_ID_PUBLISHED_FLOOD"}:
        return (
            "The operator's Telegram API credentials were rejected. "
            "Set a real API_ID and API_HASH from my.telegram.org."
        )
    if code == "PHONE_NUMBER_FLOOD":
        return (
            "Too many code requests for this number. Telegram may block requests "
            "for up to 24 hours; please wait before trying again."
        )
    if code == "SEND_CODE_UNAVAILABLE":
        return (
            "Telegram cannot send a login code to this number right now. "
            "Try again later or use another number."
        )
    if code == "AUTH_RESTART":
        return "Telegram asked to restart the login. Please start again."
    if code in {"FLOOD", "FLOOD_WAIT"}:
        wait = f" Wait {retry_after} seconds." if retry_after else ""
        return f"Telegram is rate limiting this request.{wait}"
    return "Telegram rejected the request. Please try again later."


def classify_exception(exc: BaseException) -> AuthFailure:
    if isinstance(exc, SessionPasswordNeededError):
        return AuthFailure(
            AuthOutcome.PASSWORD_REQUIRED,
            "SESSION_PASSWORD_NEEDED",
            "Two-step verification is enabled.",
        )

    if isinstance(exc, FloodWaitError):
        seconds = int(getattr(exc, "seconds", 0) or 0)
        return AuthFailure(
            AuthOutcome.FLOOD_WAIT,
            "FLOOD_WAIT",
            _message_for("FLOOD", seconds),
            retry_after=seconds,
        )

    if isinstance(exc, PhoneNumberFloodError):
        return AuthFailure(
            AuthOutcome.FLOOD_WAIT,
            "PHONE_NUMBER_FLOOD",
            _message_for("PHONE_NUMBER_FLOOD", 86_400),
            retry_after=86_400,
            fatal=True,
        )

    if isinstance(exc, (PhoneNumberInvalidError, PhoneNumberUnoccupiedError)):
        code = safe_code(exc)
        return AuthFailure(
            AuthOutcome.INVALID_PHONE,
            code,
            _message_for(code, None),
            fatal=True,
        )

    if isinstance(exc, PhoneNumberBannedError):
        return AuthFailure(
            AuthOutcome.BANNED,
            "PHONE_NUMBER_BANNED",
            _message_for("PHONE_NUMBER_BANNED", None),
            fatal=True,
        )

    if isinstance(exc, (PhoneCodeInvalidError, PhoneCodeEmptyError)):
        code = safe_code(exc)
        return AuthFailure(
            AuthOutcome.INVALID_CODE,
            code,
            _message_for(code, None),
            count_code_attempt=True,
        )

    if isinstance(exc, PhoneCodeExpiredError):
        return AuthFailure(
            AuthOutcome.CODE_EXPIRED,
            "PHONE_CODE_EXPIRED",
            _message_for("PHONE_CODE_EXPIRED", None),
            fatal=True,
        )

    if isinstance(exc, (PasswordHashInvalidError, PasswordEmptyError)):
        code = safe_code(exc)
        return AuthFailure(
            AuthOutcome.INVALID_PASSWORD,
            code,
            _message_for(code, None),
            count_password_attempt=True,
        )

    if isinstance(exc, (AuthKeyUnregisteredError, SessionExpiredError, SessionRevokedError, NotAuthorizedError)):
        code = safe_code(exc)
        return AuthFailure(
            AuthOutcome.SESSION_INVALID,
            code,
            _message_for(code, None),
            fatal=True,
        )

    if isinstance(exc, (ApiIdInvalidError, ApiIdPublishedFloodError)):
        code = safe_code(exc)
        return AuthFailure(
            AuthOutcome.CONFIG,
            code,
            _message_for(code, None),
            fatal=True,
        )

    if isinstance(exc, SendCodeUnavailableError):
        return AuthFailure(
            AuthOutcome.ERROR,
            "SEND_CODE_UNAVAILABLE",
            _message_for("SEND_CODE_UNAVAILABLE", None),
        )

    if isinstance(exc, AuthRestartError):
        return AuthFailure(
            AuthOutcome.ERROR,
            "AUTH_RESTART",
            _message_for("AUTH_RESTART", None),
            fatal=True,
        )

    if isinstance(
        exc,
        (
            ConnectionError,
            OSError,
            asyncio.TimeoutError,
            TimeoutError,
            TimedOutError,
            ServerError,
            RpcCallFailError,
        ),
    ):
        return AuthFailure(
            AuthOutcome.NETWORK,
            "NETWORK",
            "Could not reach Telegram. Check the server connection and try again.",
        )

    if isinstance(exc, RPCError):
        code = safe_code(exc)
        # Fall back to the class name for codes without dedicated classes.
        if code.startswith("PHONE_CODE_INVALID") or code.startswith("PHONE_CODE_EMPTY"):
            return AuthFailure(
                AuthOutcome.INVALID_CODE,
                code,
                _message_for("PHONE_CODE_INVALID", None),
                count_code_attempt=True,
            )
        if code.startswith("PHONE_CODE_EXPIRED") or code.startswith("PHONE_HASH_EXPIRED"):
            return AuthFailure(
                AuthOutcome.CODE_EXPIRED,
                code,
                _message_for("PHONE_CODE_EXPIRED", None),
                fatal=True,
            )
        if code.startswith("PHONE_NUMBER_BANNED"):
            return AuthFailure(
                AuthOutcome.BANNED,
                code,
                _message_for("PHONE_NUMBER_BANNED", None),
                fatal=True,
            )
        if code.startswith("PHONE_NUMBER_INVALID") or code.startswith("PHONE_NUMBER_EMPTY"):
            return AuthFailure(
                AuthOutcome.INVALID_PHONE,
                code,
                _message_for("PHONE_NUMBER_INVALID", None),
                fatal=True,
            )
        if code.startswith("PASSWORD"):
            return AuthFailure(
                AuthOutcome.INVALID_PASSWORD,
                code,
                _message_for("PASSWORD_HASH_INVALID", None),
                count_password_attempt=True,
            )
        if code.startswith("FLOOD"):
            return AuthFailure(
                AuthOutcome.FLOOD_WAIT,
                code,
                _message_for("FLOOD", 60),
                retry_after=60,
            )
        return AuthFailure(
            AuthOutcome.ERROR,
            code,
            f"Telegram rejected the login request ({code}).",
        )

    return AuthFailure(
        AuthOutcome.ERROR,
        "UNKNOWN",
        "Login failed due to an unexpected error. Please start again.",
    )
