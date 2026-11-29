"""Centralized account manager.

Phone-login accounts, uploaded ``.session`` files and ZIP imports all end up in
the same MongoDB ``accounts`` collection, share the same encrypted session store
and are connected by this single manager.  There is deliberately no second
account system.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol

from app.auth.gateway import AuthorizedUser
from app.constants import AccountStatus, AuthMethod
from app.core.redact import mask_phone, safe_exception
from app.db.models import iso_now, new_id
from app.db.repositories import DuplicateAccountError, Repositories
from app.sessions.store import SessionCorruptedError, SessionStore

logger = logging.getLogger(__name__)


class AccountError(RuntimeError):
    """A user-facing account operation error."""


class AccountClient(Protocol):
    async def connect(self) -> None: ...
    async def get_me(self) -> AuthorizedUser: ...
    async def disconnect(self) -> None: ...


ClientFactory = Callable[[str], AccountClient]
RuntimeListener = Callable[[str], Awaitable[None]]


class AccountManager:
    def __init__(
        self,
        repos: Repositories,
        session_store: SessionStore,
        client_factory: ClientFactory,
        *,
        on_runtime_change: Optional[RuntimeListener] = None,
    ) -> None:
        self._repos = repos
        self._sessions = session_store
        self._factory = client_factory
        self._runtimes: Dict[str, Any] = {}
        self._on_runtime_change = on_runtime_change
        self._lock = asyncio.Lock()

    # -- registrar used by PhoneAuthService --------------------------------
    async def register_authorized(
        self,
        owner_id: int,
        user: AuthorizedUser,
        phone_masked: str,
        method: AuthMethod,
    ) -> dict:
        return await self._create_account(
            owner_id, user, phone_masked, method, source="phone_login"
        )

    # -- imports -----------------------------------------------------------
    async def add_from_session_string(
        self,
        owner_id: int,
        session_string: str,
        method: AuthMethod,
        *,
        source: Optional[str] = None,
    ) -> dict:
        if not session_string or not session_string.strip():
            raise AccountError("The uploaded session is empty.")
        client = self._factory(session_string.strip())
        try:
            await client.connect()
            me = await client.get_me()
        except Exception as exc:  # noqa: BLE001 - converted to safe text
            logger.warning(
                "session verification failed for owner %s: %s",
                owner_id,
                safe_exception(exc),
            )
            raise AccountError(self._friendly_connection_error(exc)) from exc
        finally:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
        return await self._create_account(
            owner_id,
            me,
            mask_phone(me.phone),
            method,
            source=source or method.value,
        )

    async def _create_account(
        self,
        owner_id: int,
        user: AuthorizedUser,
        phone_masked: str,
        method: AuthMethod,
        *,
        source: Optional[str],
    ) -> dict:
        owner_id = int(owner_id)
        existing = await self._repos.accounts.get_by_tg(owner_id, int(user.user_id))
        if existing is not None:
            raise DuplicateAccountError(existing)

        session_string = user.session_string
        if not session_string:
            raise AccountError("Telegram did not return a usable session.")

        account_id = new_id("acc")
        label = await self._repos.accounts.next_label(owner_id)
        fingerprint = await self._sessions.save(
            owner_id,
            account_id,
            session_string,
            dc_id=user.dc_id,
        )
        # Drop the local reference as soon as the ciphertext is persisted.
        session_string = ""

        now = iso_now()
        doc: Dict[str, Any] = {
            "_id": account_id,
            "owner_id": owner_id,
            "label": label,
            "tg_user_id": int(user.user_id),
            "username": user.username,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "phone_masked": phone_masked or mask_phone(user.phone),
            "status": AccountStatus.OFFLINE.value,
            "auth_method": method.value,
            "session_fingerprint": fingerprint,
            "dc_id": user.dc_id,
            "enabled": True,
            "source": (source or method.value)[:80],
            "created_at": now,
            "updated_at": now,
            "last_connected_at": None,
            "last_error": None,
        }
        try:
            await self._repos.accounts.create(doc)
        except DuplicateAccountError:
            await self._sessions.delete(owner_id, account_id)
            raise
        except Exception:
            await self._sessions.delete(owner_id, account_id)
            raise

        await self._log(
            owner_id,
            "account_added",
            f"{label} added via {method.value}",
            {"account_id": account_id, "method": method.value},
        )
        logger.info(
            "account %s (%s) registered for owner %s via %s",
            label,
            account_id,
            owner_id,
            method.value,
        )

        # Best effort: connect immediately.  A failure leaves the account saved
        # with an explicit error status instead of losing the session.
        await self.connect_account(doc)
        fresh = await self._repos.accounts.get(owner_id, account_id)
        return fresh or doc

    # -- runtime -----------------------------------------------------------
    async def connect_account(self, account: Dict[str, Any]) -> bool:
        account_id = str(account["_id"])
        owner_id = int(account["owner_id"])
        if not account.get("enabled", True):
            await self._repos.accounts.update_status(
                account_id, AccountStatus.DISABLED
            )
            return False

        async with self._lock:
            existing = self._runtimes.pop(account_id, None)
        if existing is not None:
            try:
                await existing.disconnect()
            except Exception:  # noqa: BLE001
                pass

        await self._repos.accounts.update_status(account_id, AccountStatus.CONNECTING)

        try:
            session_string = await self._sessions.load(owner_id, account_id)
        except SessionCorruptedError as exc:
            await self._repos.accounts.update_status(
                account_id, AccountStatus.SESSION_ERROR, last_error=str(exc)
            )
            await self._log(
                owner_id, "account_session_error", f"{account_id}: decrypt failed"
            )
            return False
        except Exception as exc:  # noqa: BLE001 - DB/decryption failure
            logger.error(
                "could not load session for account %s: %s",
                account_id,
                safe_exception(exc),
            )
            await self._repos.accounts.update_status(
                account_id,
                AccountStatus.ERROR,
                last_error="Could not read the encrypted session from MongoDB.",
            )
            return False

        if not session_string:
            await self._repos.accounts.update_status(
                account_id,
                AccountStatus.SESSION_ERROR,
                last_error="Encrypted session data is missing.",
            )
            return False

        client = self._factory(session_string)
        try:
            await client.connect()
            me = await client.get_me()
            if int(me.user_id) != int(account["tg_user_id"]):
                await client.disconnect()
                await self._repos.accounts.update_status(
                    account_id,
                    AccountStatus.SESSION_ERROR,
                    last_error="Session belongs to a different Telegram account.",
                )
                await self._log(
                    owner_id, "account_session_mismatch", account_id
                )
                logger.error("session/account mismatch for account %s", account_id)
                return False

            async with self._lock:
                self._runtimes[account_id] = client
            await self._repos.accounts.update(
                account_id,
                {
                    "status": AccountStatus.ONLINE.value,
                    "last_connected_at": iso_now(),
                    "last_error": None,
                    "username": me.username,
                    "first_name": me.first_name,
                    "last_name": me.last_name,
                },
            )
            await self._notify_runtime_change(account_id)
            logger.info("account %s connected", account_id)
            return True
        except Exception as exc:  # noqa: BLE001
            # The runtime is registered before the final database update.  If
            # that update fails, do not leave a half-connected client behind.
            async with self._lock:
                if self._runtimes.get(account_id) is client:
                    self._runtimes.pop(account_id, None)
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            status, message = self._status_for_error(exc)
            await self._repos.accounts.update_status(
                account_id, status, last_error=message
            )
            await self._log(
                owner_id,
                "account_connect_failed",
                f"{account_id}: {type(exc).__name__}",
            )
            logger.warning(
                "account %s connection failed: %s", account_id, safe_exception(exc)
            )
            return False

    async def connect_all(self) -> Dict[str, int]:
        accounts = await self._repos.accounts.list_enabled()
        semaphore = asyncio.Semaphore(3)
        results: Dict[str, int] = {"total": len(accounts), "online": 0, "failed": 0}

        async def worker(account: Dict[str, Any]) -> None:
            async with semaphore:
                try:
                    ok = await self.connect_account(account)
                except Exception as exc:  # noqa: BLE001 - one bad account must not stop the rest
                    logger.error(
                        "account restore crashed for %s: %s",
                        account.get("_id"),
                        safe_exception(exc),
                    )
                    ok = False
                if ok:
                    results["online"] += 1
                else:
                    results["failed"] += 1

        await asyncio.gather(*(worker(account) for account in accounts), return_exceptions=True)
        logger.info(
            "account restore finished: %s/%s online",
            results["online"],
            results["total"],
        )
        return results

    async def disconnect_account(self, owner_id: int, account_id: str) -> bool:
        account = await self._repos.accounts.get(owner_id, account_id)
        if account is None:
            return False
        async with self._lock:
            client = self._runtimes.pop(account_id, None)
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
        await self._repos.accounts.update_status(account_id, AccountStatus.OFFLINE)
        await self._notify_runtime_change(account_id)
        return True

    async def disconnect_all(self) -> None:
        async with self._lock:
            runtimes = list(self._runtimes.items())
            self._runtimes.clear()
        for _, client in runtimes:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
        logger.info("all account clients disconnected")

    def get_runtime(self, account_id: str) -> Any:
        return self._runtimes.get(str(account_id))

    def runtimes(self) -> Dict[str, Any]:
        return dict(self._runtimes)

    # -- queries -----------------------------------------------------------
    async def list_accounts(self, owner_id: int) -> List[Dict[str, Any]]:
        return await self._repos.accounts.list(owner_id)

    async def get_account(self, owner_id: int, account_id: str) -> Optional[Dict[str, Any]]:
        return await self._repos.accounts.get(owner_id, account_id)

    async def get_account_by_id(self, account_id: str) -> Optional[Dict[str, Any]]:
        return await self._repos.accounts.get_any(account_id)

    async def groups_for_account(
        self, owner_id: int, account_id: str
    ) -> List[Dict[str, Any]]:
        return await self._repos.assignments.groups_for_account(owner_id, account_id)

    def set_runtime_listener(self, listener: Optional[RuntimeListener]) -> None:
        self._on_runtime_change = listener

    async def summary(self, owner_id: int) -> Dict[str, int]:
        counts = await self._repos.accounts.count_by_status(owner_id)
        counts["total"] = sum(counts.values())
        return counts

    # -- deletion ----------------------------------------------------------
    async def delete_account(self, owner_id: int, account_id: str) -> bool:
        account = await self._repos.accounts.get(owner_id, account_id)
        if account is None:
            return False
        async with self._lock:
            client = self._runtimes.pop(account_id, None)
        if client is not None:
            try:
                await client.disconnect()
            except Exception:  # noqa: BLE001
                pass
        await self._sessions.delete(owner_id, account_id)
        await self._repos.assignments.remove_for_account(account_id)
        deleted = await self._repos.accounts.delete(owner_id, account_id)
        await self._log(
            owner_id,
            "account_deleted",
            f"{account.get('label')} ({account_id})",
            {"account_id": account_id},
        )
        await self._notify_runtime_change(account_id)
        return deleted

    # -- helpers -----------------------------------------------------------
    async def _notify_runtime_change(self, account_id: str) -> None:
        if self._on_runtime_change is None:
            return
        try:
            await self._on_runtime_change(account_id)
        except Exception as exc:  # noqa: BLE001 - engine refresh must not break
            logger.debug("runtime change listener failed: %s", type(exc).__name__)

    async def _log(
        self, owner_id: int, action: str, detail: str, meta: Optional[dict] = None
    ) -> None:
        try:
            await self._repos.activity_logs.log(owner_id, action, detail, meta)
        except Exception as exc:  # noqa: BLE001
            logger.error("activity log write failed: %s", type(exc).__name__)

    @staticmethod
    def _status_for_error(exc: BaseException) -> tuple[AccountStatus, str]:
        name = type(exc).__name__
        if name in {
            "AuthKeyUnregisteredError",
            "SessionRevokedError",
            "SessionExpiredError",
            "NotAuthorizedError",
        }:
            return (
                AccountStatus.SESSION_ERROR,
                "The session is no longer authorized. Add the account again.",
            )
        if isinstance(exc, (ConnectionError, OSError, asyncio.TimeoutError, TimeoutError)):
            return (
                AccountStatus.ERROR,
                "Could not reach Telegram. The account will retry on the next restart.",
            )
        return (
            AccountStatus.ERROR,
            "Telegram rejected the connection. Check the account and try again.",
        )

    @staticmethod
    def _friendly_connection_error(exc: BaseException) -> str:
        status, message = AccountManager._status_for_error(exc)
        if status is AccountStatus.SESSION_ERROR:
            return message
        if isinstance(exc, ValueError):
            return "The uploaded file is not a valid Telethon session."
        if isinstance(exc, (ConnectionError, OSError, asyncio.TimeoutError, TimeoutError)):
            return "Could not reach Telegram to verify this session. Try again."
        return "Telegram rejected this session. Make sure it is authorized."
