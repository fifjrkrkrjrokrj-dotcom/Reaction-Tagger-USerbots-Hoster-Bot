"""Authenticated encryption for Telethon session strings at rest.

Sessions are encrypted with AES-256-GCM.  The account id and owner id are bound
as associated data, so a ciphertext copied to another account record cannot be
decrypted successfully.  The key never lives in MongoDB; it must come from the
environment (``SESSION_ENCRYPTION_KEY``).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_VERSION = b"v1"
_NONCE_BYTES = 12


class SessionCryptoError(RuntimeError):
    """Base class for encryption / decryption failures."""


class SessionDecryptError(SessionCryptoError):
    """The stored blob cannot be decrypted (wrong key, tampering, corruption)."""


def _decode_key(material: str) -> bytes:
    """Accept base64 (32 bytes), hex (64 chars) or an arbitrary passphrase."""
    raw = material.strip()
    candidates: list[bytes] = []

    padded = raw + "=" * (-len(raw) % 4)
    for decoder in (base64.urlsafe_b64decode, base64.b64decode):
        try:
            decoded = decoder(padded.encode("ascii"))
        except Exception:
            continue
        if len(decoded) == 32:
            candidates.append(decoded)

    if len(raw) == 64:
        try:
            candidates.append(bytes.fromhex(raw))
        except ValueError:
            pass

    for candidate in candidates:
        if len(candidate) == 32:
            return candidate

    # Passphrase fallback: deterministic 32-byte key.  This keeps older/simple
    # deployments working while still never storing the passphrase itself.
    return hashlib.sha256(raw.encode("utf-8")).digest()


class SessionCipher:
    def __init__(self, key_material: str) -> None:
        if not key_material or not key_material.strip():
            raise SessionCryptoError("SESSION_ENCRYPTION_KEY is empty")
        self._key = _decode_key(key_material)
        self._aes = AESGCM(self._key)

    @staticmethod
    def fingerprint(session_string: str) -> str:
        """Short, non-reversible identifier used for audit and duplicate checks."""
        digest = hashlib.sha256(session_string.encode("utf-8")).hexdigest()
        return digest[:16]

    @staticmethod
    def _aad(owner_id: int, account_id: str) -> bytes:
        return f"{int(owner_id)}:{account_id}".encode("utf-8")

    def encrypt(self, session_string: str, *, owner_id: int, account_id: str) -> bytes:
        if not session_string:
            raise SessionCryptoError("refusing to encrypt an empty session string")
        nonce = os.urandom(_NONCE_BYTES)
        ciphertext = self._aes.encrypt(
            nonce, session_string.encode("utf-8"), self._aad(owner_id, account_id)
        )
        return _VERSION + nonce + ciphertext

    def decrypt(self, blob: bytes, *, owner_id: int, account_id: str) -> str:
        if not isinstance(blob, (bytes, bytearray)) or len(blob) <= len(_VERSION) + _NONCE_BYTES:
            raise SessionDecryptError("session record is empty or truncated")
        data = bytes(blob)
        if not data.startswith(_VERSION):
            raise SessionDecryptError("unsupported session record version")
        nonce = data[len(_VERSION) : len(_VERSION) + _NONCE_BYTES]
        ciphertext = data[len(_VERSION) + _NONCE_BYTES :]
        try:
            plaintext = self._aes.decrypt(
                nonce, ciphertext, self._aad(owner_id, account_id)
            )
        except InvalidTag as exc:
            raise SessionDecryptError(
                "session record could not be decrypted (wrong key or corrupted data)"
            ) from exc
        return plaintext.decode("utf-8")

    @staticmethod
    def keys_match(key_a: str, key_b: str) -> bool:
        return hmac.compare_digest(_decode_key(key_a), _decode_key(key_b))

    @staticmethod
    def generate_key() -> str:
        """Convenience for ``scripts/generate_key.py``."""
        return base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")


def generate_key() -> str:
    return SessionCipher.generate_key()


def parse_key_fingerprint(key_material: str) -> Optional[str]:
    """Public, non-secret key fingerprint to detect accidental key changes."""
    try:
        key = _decode_key(key_material)
    except Exception:  # pragma: no cover - defensive
        return None
    return hashlib.sha256(key).hexdigest()[:12]
