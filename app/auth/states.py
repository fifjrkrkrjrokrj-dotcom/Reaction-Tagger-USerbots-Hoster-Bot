"""Authentication primitives: validation, state and result objects.

No network access here, which makes the state machine fully unit testable.
"""

from __future__ import annotations

import re
import time
import unicodedata
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional

from app.constants import AuthState

_WHITESPACE = re.compile(r"\s+")
_NON_DIGIT = re.compile(r"[^\d]")
_PHONE_CHARS = re.compile(r"[+\d\s().\-]+")
_WORD_CODE = re.compile(r"[A-Za-z][A-Za-z '\-]{0,62}")


class InvalidPhoneError(ValueError):
    pass


class InvalidCodeError(ValueError):
    pass


def normalize_phone(raw: str) -> str:
    """Normalize a phone number to ``+<digits>`` international form.

    Accepts spaces, dashes, parentheses, dots and a leading ``00``.  Rejects
    letters and other junk rather than silently turning ``abc123`` into a
    valid-looking number.
    """
    if raw is None or not str(raw).strip():
        raise InvalidPhoneError("Please send your phone number in international format.")
    text = unicodedata.normalize("NFKC", str(raw)).strip()
    if not _PHONE_CHARS.fullmatch(text):
        raise InvalidPhoneError(
            "Phone number contains characters that are not allowed. "
            "Use digits with an optional leading +."
        )
    if "+" in text[1:]:
        raise InvalidPhoneError("The leading '+' is only allowed at the start.")
    has_plus = text.startswith("+")
    digits = _NON_DIGIT.sub("", text)
    if not has_plus and digits.startswith("00"):
        digits = digits[2:]
    if not digits:
        raise InvalidPhoneError("Phone number must contain digits.")
    if not (7 <= len(digits) <= 15):
        raise InvalidPhoneError(
            "Phone number must be 7-15 digits including the country code."
        )
    return f"+{digits}"


def normalize_login_code(
    raw: str,
    *,
    expected_length: Optional[int] = None,
    allow_words: bool = False,
) -> str:
    """Validate an OTP while preserving leading zeros.

    Telegram shows codes as e.g. ``1 2 3 4 5``; all whitespace and dashes are
    removed.  When Telegram told us the code length, the input must match it
    exactly.  The result is always a string, never an int.
    """
    if raw is None or not str(raw).strip():
        raise InvalidCodeError("The code is empty.")
    text = unicodedata.normalize("NFKC", str(raw)).strip()

    if allow_words:
        text = _WHITESPACE.sub(" ", text)
        if not _WORD_CODE.fullmatch(text):
            raise InvalidCodeError("That does not look like the login code.")
        return text

    if not re.fullmatch(r"[\d\s\-]+", text):
        raise InvalidCodeError("The code must contain digits only.")
    digits = re.sub(r"[\s\-]", "", text)
    if not digits:
        raise InvalidCodeError("The code is empty.")
    if expected_length:
        if len(digits) != int(expected_length):
            raise InvalidCodeError(
                f"The code must be exactly {int(expected_length)} digits."
            )
    elif not (3 <= len(digits) <= 8):
        raise InvalidCodeError("The code must be 3-8 digits long.")
    return digits


def format_code_length(code_length: Optional[int]) -> str:
    if code_length:
        return f"{int(code_length)} digits"
    return "the number of digits shown in Telegram"


@dataclass
class PendingLogin:
    owner_id: int
    login_id: str
    phone: str = field(repr=False)
    phone_masked: str
    phone_code_hash: str = field(default="", repr=False)
    state: AuthState = AuthState.AWAITING_CODE
    code_length: Optional[int] = None
    delivery: Optional[str] = None
    next_delivery: Optional[str] = None
    created_at: float = 0.0
    updated_at: float = 0.0
    ttl_seconds: float = 600.0
    code_attempts: int = 0
    password_attempts: int = 0
    resend_attempts: int = 0
    busy: bool = False
    gateway: Any = field(default=None, repr=False, compare=False)
    expected_account_id: Optional[str] = None

    def expired(self, now: Optional[float] = None) -> bool:
        reference = time.monotonic() if now is None else now
        return (reference - float(self.created_at)) >= float(self.ttl_seconds)

    def touch(self) -> None:
        self.updated_at = time.monotonic()

    def wipe(self) -> None:
        """Drop every credential-bearing value held by this object."""
        self.phone = ""
        self.phone_code_hash = ""
        self.gateway = None
        self.busy = False


class AuthOutcome(str, Enum):
    CODE_SENT = "code_sent"
    AUTHORIZED = "authorized"
    PASSWORD_REQUIRED = "password_required"
    INVALID_PHONE = "invalid_phone"
    INVALID_CODE = "invalid_code"
    CODE_EXPIRED = "code_expired"
    INVALID_PASSWORD = "invalid_password"
    FLOOD_WAIT = "flood_wait"
    NETWORK = "network"
    BANNED = "banned"
    SESSION_INVALID = "session_invalid"
    CONFIG = "config"
    DUPLICATE = "duplicate"
    TOO_MANY_ATTEMPTS = "too_many_attempts"
    NO_PENDING = "no_pending"
    ALREADY_AUTHORIZED = "already_authorized"
    CANCELLED = "cancelled"
    EXPIRED = "expired"
    ERROR = "error"


@dataclass
class AuthResult:
    outcome: AuthOutcome
    state: AuthState
    message: str
    login_id: Optional[str] = None
    phone_masked: Optional[str] = None
    attempts_left: Optional[int] = None
    retry_after: Optional[int] = None
    code_length: Optional[int] = None
    delivery: Optional[str] = None
    account: Optional[dict] = None

    @property
    def ok(self) -> bool:
        return self.outcome in {AuthOutcome.CODE_SENT, AuthOutcome.AUTHORIZED}

    @property
    def terminal(self) -> bool:
        return self.state in {AuthState.FAILED, AuthState.EXPIRED, AuthState.CANCELLED}
