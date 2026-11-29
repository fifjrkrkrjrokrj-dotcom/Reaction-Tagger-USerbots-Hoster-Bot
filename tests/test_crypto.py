"""AES-256-GCM session encryption tests."""

from __future__ import annotations

import base64
import os

import pytest

from app.core.crypto import (
    SessionCipher,
    SessionCryptoError,
    SessionDecryptError,
    generate_key,
    parse_key_fingerprint,
)


def key() -> str:
    return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def test_roundtrip_and_ciphertext_does_not_contain_plaintext():
    cipher = SessionCipher(key())
    plaintext = "1" + "A" * 400
    blob = cipher.encrypt(plaintext, owner_id=1, account_id="acc_1")
    assert isinstance(blob, bytes)
    assert plaintext.encode() not in blob
    assert blob.startswith(b"v1")
    assert cipher.decrypt(blob, owner_id=1, account_id="acc_1") == plaintext


def test_aad_binds_owner_and_account():
    cipher = SessionCipher(key())
    blob = cipher.encrypt("session", owner_id=1, account_id="acc_1")
    with pytest.raises(SessionDecryptError):
        cipher.decrypt(blob, owner_id=2, account_id="acc_1")
    with pytest.raises(SessionDecryptError):
        cipher.decrypt(blob, owner_id=1, account_id="acc_2")


def test_tampering_is_detected():
    cipher = SessionCipher(key())
    blob = bytearray(cipher.encrypt("session", owner_id=1, account_id="acc_1"))
    blob[-1] ^= 0x01
    with pytest.raises(SessionDecryptError):
        cipher.decrypt(bytes(blob), owner_id=1, account_id="acc_1")


def test_wrong_key_fails():
    blob = SessionCipher(key()).encrypt("session", owner_id=1, account_id="acc_1")
    with pytest.raises(SessionDecryptError):
        SessionCipher(key()).decrypt(blob, owner_id=1, account_id="acc_1")


def test_empty_and_invalid_inputs():
    with pytest.raises(SessionCryptoError):
        SessionCipher("")
    with pytest.raises(SessionCryptoError):
        SessionCipher(key()).encrypt("", owner_id=1, account_id="acc_1")
    cipher = SessionCipher(key())
    with pytest.raises(SessionDecryptError):
        cipher.decrypt(b"", owner_id=1, account_id="acc_1")
    with pytest.raises(SessionDecryptError):
        cipher.decrypt(b"v2" + b"x" * 40, owner_id=1, account_id="acc_1")


def test_key_fingerprint_is_stable_and_non_secret():
    material = key()
    fingerprint = parse_key_fingerprint(material)
    assert fingerprint
    assert fingerprint == parse_key_fingerprint(material)
    assert material not in fingerprint
    assert len(fingerprint) == 12


def test_keys_match_accepts_equivalent_hex_and_base64():
    raw = os.urandom(32)
    b64 = base64.urlsafe_b64encode(raw).decode("ascii")
    hexed = raw.hex()
    assert SessionCipher.keys_match(b64, hexed) is True
    assert SessionCipher.keys_match(b64, base64.urlsafe_b64encode(os.urandom(32)).decode()) is False


def test_generate_key_roundtrip():
    material = generate_key()
    cipher = SessionCipher(material)
    blob = cipher.encrypt("session", owner_id=1, account_id="acc_1")
    assert cipher.decrypt(blob, owner_id=1, account_id="acc_1") == "session"
