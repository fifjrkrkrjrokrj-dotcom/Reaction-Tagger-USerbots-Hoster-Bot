"""Privacy helpers: phone masking and log scrubbing.

OTPs and 2FA passwords are never passed to these helpers in the first place;
they are only handled in memory by the authentication service.  This module is
the second line of defence for logs, admin output and history records.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Mapping

_PHONE_RE = re.compile(r"(?<![\w])(\+?\d{10,15})(?![\w])")
_LONG_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-]{80,}")
_SECRET_KEY_RE = re.compile(
    r"(password|passwd|otp|code|session|token|api_hash|hash|secret|key)",
    re.IGNORECASE,
)
_RPC_CODE_RE = re.compile(r"\b([A-Z][A-Z0-9_]{2,63})\b")

_SECRET_KEYS = {
    "password",
    "passwd",
    "two_step_password",
    "2fa",
    "otp",
    "code",
    "login_code",
    "session",
    "session_string",
    "token",
    "bot_token",
    "api_hash",
    "phone_code_hash",
    "secret",
    "encryption_key",
}


def mask_phone(phone: str | None) -> str:
    """Return ``+91XXXXXXXXXX`` style output, never the full number."""
    if not phone:
        return "—"
    digits = re.sub(r"\D", "", str(phone))
    if not digits:
        return "—"
    if len(digits) <= 4:
        keep = 1
    elif len(digits) <= 10:
        keep = 1
    else:
        keep = 2
    return "+" + digits[:keep] + "X" * max(1, len(digits) - keep)


def mask_username(username: str | None) -> str:
    if not username:
        return "—"
    return "@" + username


def scrub_text(text: str) -> str:
    """Best-effort redaction for third-party log lines."""
    if not text:
        return text
    text = _PHONE_RE.sub(lambda m: mask_phone(m.group(1)), text)
    text = _LONG_TOKEN_RE.sub("<redacted-token>", text)
    return text


def scrub_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in _SECRET_KEYS or _SECRET_KEY_RE.fullmatch(str(key)):
                cleaned[key] = "<redacted>"
            else:
                cleaned[key] = scrub_value(item)
        return cleaned
    if isinstance(value, (list, tuple, set)):
        return [scrub_value(item) for item in value]
    if isinstance(value, str):
        return scrub_text(value)
    return value


def safe_exception(exc: BaseException) -> str:
    """Describe an exception without leaking messages that may contain secrets."""
    name = type(exc).__name__
    code = getattr(exc, "message", None)
    if isinstance(code, str):
        match = _RPC_CODE_RE.fullmatch(code.strip())
        if match:
            return f"{name}({match.group(1)})"
    return name


class SensitiveDataFilter(logging.Filter):
    """Logging filter that masks phone numbers and long tokens."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - malformed log record
            return True
        scrubbed = scrub_text(message)
        if scrubbed != message:
            record.msg = scrubbed
            record.args = ()
        return True


def install_log_scrubbing() -> None:
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, SensitiveDataFilter) for f in handler.filters):
            handler.addFilter(SensitiveDataFilter())
