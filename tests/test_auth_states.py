"""Validation and state-machine primitive tests (no network)."""

from __future__ import annotations

import pytest

from app.auth.states import (
    AuthOutcome,
    AuthState,
    InvalidCodeError,
    InvalidPhoneError,
    PendingLogin,
    normalize_login_code,
    normalize_phone,
)
from app.core.redact import mask_phone


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("+919876543210", "+919876543210"),
        ("+91 98765 43210", "+919876543210"),
        ("+91-98765-43210", "+919876543210"),
        ("00919876543210", "+919876543210"),
        ("+1 (555) 010-9999", "+15550109999"),
    ],
)
def test_normalize_phone_accepts_international_forms(raw, expected):
    assert normalize_phone(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "   ", "abcdefgh", "123", "+91+9876543210", "++919876543210"],
)
def test_normalize_phone_rejects_bad_input(raw):
    with pytest.raises(InvalidPhoneError):
        normalize_phone(raw)


def test_mask_phone_keeps_country_code_only():
    masked = mask_phone("+919876543210")
    assert masked.startswith("+91")
    assert masked.endswith("XX")
    assert "9876543210" not in masked
    assert len(masked) == len("+919876543210")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("00123", "00123"),
        (" 00123 ", "00123"),
        ("0 0 1 2 3", "00123"),
        ("00-123", "00123"),
    ],
)
def test_normalize_login_code_preserves_leading_zeros(raw, expected):
    assert normalize_login_code(raw, expected_length=5) == expected


def test_normalize_login_code_rejects_wrong_length_and_words():
    with pytest.raises(InvalidCodeError):
        normalize_login_code("123", expected_length=5)
    with pytest.raises(InvalidCodeError):
        normalize_login_code("12a45", expected_length=5)
    with pytest.raises(InvalidCodeError):
        normalize_login_code("", expected_length=5)


def test_normalize_login_code_allows_sms_word_codes():
    assert normalize_login_code("hello world", allow_words=True) == "hello world"


def test_pending_login_expires_and_wipe_clears_credentials():
    pending = PendingLogin(
        owner_id=1,
        login_id="login_1",
        phone="+919876543210",
        phone_masked="+91XXXXXXXXXX",
        phone_code_hash="hash",
        created_at=100.0,
        ttl_seconds=10.0,
        gateway=object(),
    )
    assert pending.expired(105.0) is False
    assert pending.expired(110.0) is True
    pending.wipe()
    assert pending.phone == ""
    assert pending.phone_code_hash == ""
    assert pending.gateway is None


def test_auth_result_terminal_flags():
    from app.auth.states import AuthResult

    assert AuthResult(AuthOutcome.CODE_SENT, AuthState.AWAITING_CODE, "x").terminal is False
    assert AuthResult(AuthOutcome.AUTHORIZED, AuthState.AUTHORIZED, "x").ok is True
    assert AuthResult(AuthOutcome.BANNED, AuthState.FAILED, "x").terminal is True
