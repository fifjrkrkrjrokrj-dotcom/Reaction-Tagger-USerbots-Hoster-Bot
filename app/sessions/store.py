"""Encrypted session persistence backed by MongoDB.

MongoDB Atlas is the source of truth.  Nothing is written to a local session
file, so moving the bot to another VPS does not lose accounts.  Only ciphertext
is stored; decryption happens on demand when an account is connected.
"""

from __future__ import annotations

import logging
from typing import Optional

from app.core.crypto import SessionCipher
from app.db.repositories import SessionsRepo

logger = logging.getLogger(__name__)


class SessionCorruptedError(RuntimeError):
    """The encrypted session exists but cannot be decrypted or is missing."""


class SessionStore:
    def __init__(self, cipher: SessionCipher, sessions: SessionsRepo) -> None:
        self._cipher = cipher
        self._sessions = sessions

    async def save(
        self,
        owner_id: int,
        account_id: str,
        session_string: str,
        *,
        dc_id: Optional[int] = None,
    ) -> str:
        fingerprint = self._cipher.fingerprint(session_string)
        ciphertext = self._cipher.encrypt(
            session_string, owner_id=owner_id, account_id=account_id
        )
        await self._sessions.save(
            owner_id,
            account_id,
            ciphertext,
            fingerprint=fingerprint,
            dc_id=dc_id,
        )
        logger.info(
            "encrypted session stored for account %s (fingerprint=%s)",
            account_id,
            fingerprint,
        )
        return fingerprint

    async def load(self, owner_id: int, account_id: str) -> Optional[str]:
        doc = await self._sessions.get(owner_id, account_id)
        if not doc:
            return None
        ciphertext = doc.get("ciphertext")
        try:
            return self._cipher.decrypt(
                ciphertext, owner_id=owner_id, account_id=account_id
            )
        except Exception as exc:  # noqa: BLE001 - corrupted data or wrong key
            logger.error(
                "session for account %s cannot be decrypted (%s)",
                account_id,
                type(exc).__name__,
            )
            raise SessionCorruptedError(
                "Stored session cannot be decrypted. Check that "
                "SESSION_ENCRYPTION_KEY matches the key used when the account "
                "was added."
            ) from exc

    async def exists(self, owner_id: int, account_id: str) -> bool:
        return await self._sessions.get(owner_id, account_id) is not None

    async def delete(self, owner_id: int, account_id: str) -> bool:
        removed = await self._sessions.delete(owner_id, account_id)
        if removed:
            logger.info("encrypted session deleted for account %s", account_id)
        return removed

    async def fingerprint(self, owner_id: int, account_id: str) -> Optional[str]:
        doc = await self._sessions.get(owner_id, account_id)
        return doc.get("fingerprint") if doc else None
