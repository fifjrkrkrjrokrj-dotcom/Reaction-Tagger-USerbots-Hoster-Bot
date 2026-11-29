"""Redaction helpers."""

from __future__ import annotations

from app.core.redact import (
    SensitiveDataFilter,
    mask_phone,
    safe_exception,
    scrub_text,
    scrub_value,
)


def test_mask_phone_never_leaks_full_number():
    for phone in ("+919876543210", "919876543210", "+15550109999"):
        masked = mask_phone(phone)
        assert "9876543210" not in masked
        assert masked.startswith("+")
    assert mask_phone(None) == "—"
    assert mask_phone("") == "—"


def test_scrub_text_masks_phone_and_long_tokens():
    token = "A" * 100
    text = f"phone +919876543210 token {token}"
    scrubbed = scrub_text(text)
    assert "9876543210" not in scrubbed
    assert token not in scrubbed
    assert "<redacted-token>" in scrubbed


def test_scrub_value_removes_secret_keys_recursively():
    value = {
        "password": "secret",
        "otp": "00123",
        "nested": {"session_string": "1abc", "safe": "visible"},
        "list": [{"api_hash": "abc"}],
    }
    cleaned = scrub_value(value)
    assert cleaned["password"] == "<redacted>"
    assert cleaned["otp"] == "<redacted>"
    assert cleaned["nested"]["session_string"] == "<redacted>"
    assert cleaned["nested"]["safe"] == "visible"
    assert cleaned["list"][0]["api_hash"] == "<redacted>"


def test_safe_exception_returns_only_class_and_rpc_code():
    class PhoneCodeInvalidError(Exception):
        message = "PHONE_CODE_INVALID"

    assert safe_exception(PhoneCodeInvalidError()) == "PhoneCodeInvalidError(PHONE_CODE_INVALID)"
    assert safe_exception(ValueError("secret detail")) == "ValueError"


def test_logging_filter_scrubs_message():
    import logging

    record = logging.LogRecord(
        "test", logging.INFO, __file__, 1, "phone +919876543210", None, None
    )
    assert SensitiveDataFilter().filter(record) is True
    assert "9876543210" not in record.getMessage()
