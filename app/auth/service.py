"""Interactive phone-number authentication state machine.

Flow::

    START -> PHONE -> SEND OTP -> OTP -> CHECK 2FA -> (2FA) -> SUCCESS
          -> SAVE SESSION (registrar) -> ACCOUNT DASHBOARD

Design rules
------------
* One :class:`PendingLogin` per ``(owner_id, login_id)``; a stale FSM message
  can never touch a newer login.
* OTPs and passwords only exist inside the coroutine that received them.  They
  are never written to MongoDB, FSM storage, logs or history.
* Authentication times out automatically; expired clients are disconnected.
* Telegram's security restrictions are never bypassed: no retry loops, no
  FloodWait sleeping, a small attempt budget and a hard restart requirement.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Dict, List, Optional, Tuple

from telethon.errors import SessionPasswordNeededError

from app.auth.errors import AuthFailure, classify_exception, safe_code
from app.auth.gateway import AuthorizedUser, LoginGateway
from app.auth.states import (
    AuthOutcome,
    AuthResult,
    AuthState,
    InvalidCodeError,
    InvalidPhoneError,
    PendingLogin,
    normalize_login_code,
    normalize_phone,
)
from app.constants import AuthMethod, LoginStatus
from app.core.redact import mask_phone
from app.db.models import new_id

logger = logging.getLogger(__name__)

GatewayFactory = Callable[[], LoginGateway]
Registrar = Callable[[int, AuthorizedUser, str, AuthMethod], Awaitable[dict]]
HistoryRecorder = Callable[..., Awaitable[None]]


@dataclass(frozen=True)
class ExpiredLogin:
    owner_id: int
    login_id: str
    phone_masked: str


class PhoneAuthService:
    def __init__(
        self,
        gateway_factory: GatewayFactory,
        *,
        registrar: Optional[Registrar] = None,
        history: Optional[HistoryRecorder] = None,
        ttl_seconds: float = 600.0,
        max_code_attempts: int = 3,
        max_password_attempts: int = 3,
        max_resends: int = 3,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._factory = gateway_factory
        self._registrar = registrar
        self._history = history
        self._ttl = float(ttl_seconds)
        self._max_code = max(1, int(max_code_attempts))
        self._max_password = max(1, int(max_password_attempts))
        self._max_resends = max(0, int(max_resends))
        self._clock = clock
        self._pending: Dict[Tuple[int, str], PendingLogin] = {}
        self._completed: Dict[Tuple[int, str], float] = {}

    # -- introspection -----------------------------------------------------
    def has_pending(self, owner_id: int) -> bool:
        return any(
            key[0] == int(owner_id) and not pending.expired(self._clock())
            for key, pending in self._pending.items()
        )

    def active(self, owner_id: int, login_id: str) -> Optional[PendingLogin]:
        pending = self._pending.get((int(owner_id), str(login_id)))
        if pending is None or pending.expired(self._clock()):
            return None
        return pending

    def state_of(self, owner_id: int, login_id: str) -> AuthState:
        pending = self._pending.get((int(owner_id), str(login_id)))
        if pending is None:
            return AuthState.IDLE
        return AuthState.EXPIRED if pending.expired(self._clock()) else pending.state

    # -- step 1: phone -----------------------------------------------------
    async def begin(self, owner_id: int, raw_phone: str) -> AuthResult:
        owner_id = int(owner_id)
        try:
            phone = normalize_phone(raw_phone)
        except InvalidPhoneError as exc:
            return AuthResult(AuthOutcome.INVALID_PHONE, AuthState.IDLE, str(exc))

        # Starting a new login supersedes any older half-finished one for this
        # owner.  Other owners are untouched, and login ids still isolate flows.
        await self._cancel_owner_pending(owner_id, code="SUPERSEDED")

        login_id = new_id("login")
        masked = mask_phone(phone)
        gateway = self._factory()
        try:
            await gateway.connect()
            info = await gateway.send_code(phone)
        except Exception as exc:  # noqa: BLE001 - classified below
            await _safe_disconnect(gateway)
            failure = classify_exception(exc)
            await self._record(
                owner_id,
                status=LoginStatus.FAILED,
                error_code=failure.code,
                phone_masked=masked,
            )
            logger.warning(
                "phone login code request failed for owner %s: %s",
                owner_id,
                failure.code,
            )
            return _failure_result(failure, AuthState.IDLE, login_id, masked)

        now = self._clock()
        pending = PendingLogin(
            owner_id=owner_id,
            login_id=login_id,
            phone=phone,
            phone_masked=masked,
            phone_code_hash=info.phone_code_hash,
            state=AuthState.AWAITING_CODE,
            code_length=info.code_length,
            delivery=info.delivery,
            next_delivery=info.next_delivery,
            created_at=now,
            updated_at=now,
            ttl_seconds=self._ttl,
            gateway=gateway,
        )
        self._pending[(owner_id, login_id)] = pending
        logger.info("login code requested for owner %s", owner_id)
        return AuthResult(
            AuthOutcome.CODE_SENT,
            AuthState.AWAITING_CODE,
            "Telegram verification code sent.",
            login_id=login_id,
            phone_masked=masked,
            attempts_left=self._max_code,
            code_length=info.code_length,
            delivery=info.delivery,
        )

    # -- step 2: OTP -------------------------------------------------------
    async def submit_code(self, owner_id: int, login_id: str, raw_code: str) -> AuthResult:
        owner_id = int(owner_id)
        key = (owner_id, str(login_id))
        pending = self._pending.get(key)
        if pending is None:
            if key in self._completed:
                return AuthResult(
                    AuthOutcome.ALREADY_AUTHORIZED,
                    AuthState.AUTHORIZED,
                    "This login has already been completed.",
                    login_id=str(login_id),
                )
            return _no_pending(login_id)

        if pending.expired(self._clock()):
            await self._drop(key, status=LoginStatus.EXPIRED, code="LOGIN_TIMEOUT")
            return AuthResult(
                AuthOutcome.EXPIRED,
                AuthState.EXPIRED,
                "The login timed out. Please start again.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
            )

        if pending.state == AuthState.AWAITING_PASSWORD:
            return AuthResult(
                AuthOutcome.PASSWORD_REQUIRED,
                AuthState.AWAITING_PASSWORD,
                "Two-step verification is enabled. Send your password.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
                attempts_left=max(0, self._max_password - pending.password_attempts),
            )
        if pending.state != AuthState.AWAITING_CODE:
            return _no_pending(login_id)
        if pending.busy:
            return AuthResult(
                AuthOutcome.ERROR,
                pending.state,
                "Your code is already being checked. Please wait a moment.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
            )

        allow_words = pending.delivery in {"SentCodeTypeSmsWord", "SentCodeTypeSmsPhrase"}
        try:
            code = normalize_login_code(
                raw_code,
                expected_length=pending.code_length,
                allow_words=allow_words,
            )
        except InvalidCodeError as exc:
            pending.code_attempts += 1
            if pending.code_attempts >= self._max_code:
                await self._drop(
                    key, status=LoginStatus.FAILED, code="TOO_MANY_CODE_ATTEMPTS"
                )
                return AuthResult(
                    AuthOutcome.TOO_MANY_ATTEMPTS,
                    AuthState.FAILED,
                    "Too many incorrect codes. Please start the login again.",
                    login_id=str(login_id),
                    phone_masked=pending.phone_masked,
                )
            return AuthResult(
                AuthOutcome.INVALID_CODE,
                AuthState.AWAITING_CODE,
                str(exc),
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
                attempts_left=self._max_code - pending.code_attempts,
            )

        pending.busy = True
        try:
            user = await pending.gateway.sign_in_code(
                pending.phone, code, pending.phone_code_hash
            )
        except SessionPasswordNeededError:
            pending.state = AuthState.AWAITING_PASSWORD
            pending.touch()
            return AuthResult(
                AuthOutcome.PASSWORD_REQUIRED,
                AuthState.AWAITING_PASSWORD,
                "Two-step verification is enabled.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
                attempts_left=self._max_password - pending.password_attempts,
            )
        except Exception as exc:  # noqa: BLE001 - classified below
            failure = classify_exception(exc)
            return await self._handle_code_failure(key, pending, failure)
        finally:
            pending.busy = False

        return await self._finalize(pending, user)

    async def _handle_code_failure(
        self, key: Tuple[int, str], pending: PendingLogin, failure: AuthFailure
    ) -> AuthResult:
        if failure.outcome == AuthOutcome.INVALID_CODE:
            pending.code_attempts += 1
            if pending.code_attempts >= self._max_code:
                await self._drop(
                    key, status=LoginStatus.FAILED, code="TOO_MANY_CODE_ATTEMPTS"
                )
                return AuthResult(
                    AuthOutcome.TOO_MANY_ATTEMPTS,
                    AuthState.FAILED,
                    "Too many incorrect codes. Please start the login again.",
                    login_id=pending.login_id,
                    phone_masked=pending.phone_masked,
                )
            return AuthResult(
                AuthOutcome.INVALID_CODE,
                AuthState.AWAITING_CODE,
                failure.message,
                login_id=pending.login_id,
                phone_masked=pending.phone_masked,
                attempts_left=self._max_code - pending.code_attempts,
            )

        if failure.outcome == AuthOutcome.PASSWORD_REQUIRED:
            pending.state = AuthState.AWAITING_PASSWORD
            pending.touch()
            return AuthResult(
                AuthOutcome.PASSWORD_REQUIRED,
                AuthState.AWAITING_PASSWORD,
                failure.message,
                login_id=pending.login_id,
                phone_masked=pending.phone_masked,
                attempts_left=self._max_password - pending.password_attempts,
            )

        if failure.fatal:
            await self._drop(
                key, status=LoginStatus.FAILED, code=failure.code
            )
            logger.warning(
                "fatal login error for owner %s: %s", pending.owner_id, failure.code
            )
            return _failure_result(
                failure, AuthState.FAILED, pending.login_id, pending.phone_masked
            )

        # FloodWait / network / server errors keep the pending login alive so the
        # owner can retry the same code later without starting over.
        return _failure_result(
            failure, pending.state, pending.login_id, pending.phone_masked
        )

    # -- step 3: 2FA -------------------------------------------------------
    async def submit_password(
        self, owner_id: int, login_id: str, password: str
    ) -> AuthResult:
        owner_id = int(owner_id)
        key = (owner_id, str(login_id))
        pending = self._pending.get(key)
        if pending is None:
            if key in self._completed:
                return AuthResult(
                    AuthOutcome.ALREADY_AUTHORIZED,
                    AuthState.AUTHORIZED,
                    "This login has already been completed.",
                    login_id=str(login_id),
                )
            return _no_pending(login_id)

        if pending.expired(self._clock()):
            await self._drop(key, status=LoginStatus.EXPIRED, code="LOGIN_TIMEOUT")
            return AuthResult(
                AuthOutcome.EXPIRED,
                AuthState.EXPIRED,
                "The login timed out. Please start again.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
            )
        if pending.state != AuthState.AWAITING_PASSWORD:
            return AuthResult(
                AuthOutcome.ERROR,
                pending.state,
                "No two-step password is required for this login.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
            )
        if pending.busy:
            return AuthResult(
                AuthOutcome.ERROR,
                pending.state,
                "Your password is already being checked. Please wait a moment.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
            )
        if not password:
            return AuthResult(
                AuthOutcome.INVALID_PASSWORD,
                AuthState.AWAITING_PASSWORD,
                "The password cannot be empty.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
                attempts_left=max(0, self._max_password - pending.password_attempts),
            )

        pending.busy = True
        try:
            user = await pending.gateway.sign_in_password(password)
        except Exception as exc:  # noqa: BLE001 - classified below
            failure = classify_exception(exc)
            if failure.outcome == AuthOutcome.INVALID_PASSWORD:
                pending.password_attempts += 1
                if pending.password_attempts >= self._max_password:
                    await self._drop(
                        key, status=LoginStatus.FAILED, code="TOO_MANY_PASSWORD_ATTEMPTS"
                    )
                    return AuthResult(
                        AuthOutcome.TOO_MANY_ATTEMPTS,
                        AuthState.FAILED,
                        "Too many incorrect passwords. Please start the login again.",
                        login_id=str(login_id),
                        phone_masked=pending.phone_masked,
                    )
                return AuthResult(
                    AuthOutcome.INVALID_PASSWORD,
                    AuthState.AWAITING_PASSWORD,
                    failure.message,
                    login_id=str(login_id),
                    phone_masked=pending.phone_masked,
                    attempts_left=self._max_password - pending.password_attempts,
                )
            if failure.fatal:
                await self._drop(key, status=LoginStatus.FAILED, code=failure.code)
                logger.warning(
                    "fatal 2FA error for owner %s: %s", owner_id, failure.code
                )
                return _failure_result(
                    failure, AuthState.FAILED, pending.login_id, pending.phone_masked
                )
            return _failure_result(
                failure, AuthState.AWAITING_PASSWORD, pending.login_id, pending.phone_masked
            )
        finally:
            # Best effort: drop the local reference immediately.
            password = ""
            pending.busy = False

        return await self._finalize(pending, user)

    # -- resend / cancel ---------------------------------------------------
    async def resend_code(
        self, owner_id: int, login_id: str, *, force_sms: bool = False
    ) -> AuthResult:
        key = (int(owner_id), str(login_id))
        pending = self._pending.get(key)
        if pending is None:
            return _no_pending(login_id)
        if pending.expired(self._clock()):
            await self._drop(key, status=LoginStatus.EXPIRED, code="LOGIN_TIMEOUT")
            return AuthResult(
                AuthOutcome.EXPIRED,
                AuthState.EXPIRED,
                "The login timed out. Please start again.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
            )
        if pending.state != AuthState.AWAITING_CODE:
            return AuthResult(
                AuthOutcome.ERROR,
                pending.state,
                "There is no verification code request to resend.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
            )
        if pending.resend_attempts >= self._max_resends:
            return AuthResult(
                AuthOutcome.TOO_MANY_ATTEMPTS,
                pending.state,
                "You have requested too many codes. Cancel and start the login again.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
            )
        if pending.busy:
            return AuthResult(
                AuthOutcome.ERROR,
                pending.state,
                "Please wait for the current check to finish.",
                login_id=str(login_id),
                phone_masked=pending.phone_masked,
            )

        try:
            info = await pending.gateway.send_code(pending.phone, force_sms=force_sms)
        except Exception as exc:  # noqa: BLE001
            failure = classify_exception(exc)
            if failure.fatal:
                await self._drop(key, status=LoginStatus.FAILED, code=failure.code)
                return _failure_result(
                    failure, AuthState.FAILED, pending.login_id, pending.phone_masked
                )
            return _failure_result(
                failure, pending.state, pending.login_id, pending.phone_masked
            )

        pending.phone_code_hash = info.phone_code_hash
        pending.code_length = info.code_length
        pending.delivery = info.delivery
        pending.next_delivery = info.next_delivery
        pending.resend_attempts += 1
        pending.created_at = self._clock()
        pending.touch()
        logger.info("login code resent for owner %s", owner_id)
        return AuthResult(
            AuthOutcome.CODE_SENT,
            AuthState.AWAITING_CODE,
            "A new verification code was requested.",
            login_id=pending.login_id,
            phone_masked=pending.phone_masked,
            attempts_left=self._max_code - pending.code_attempts,
            code_length=pending.code_length,
            delivery=pending.delivery,
        )

    async def cancel(
        self, owner_id: int, login_id: str, *, reason: str = "USER_CANCELLED"
    ) -> bool:
        key = (int(owner_id), str(login_id))
        if key not in self._pending:
            return False
        await self._drop(key, status=LoginStatus.CANCELLED, code=reason)
        return True

    async def cancel_all(self, owner_id: int, *, reason: str = "USER_CANCELLED") -> int:
        keys = [key for key in self._pending if key[0] == int(owner_id)]
        for key in keys:
            await self._drop(key, status=LoginStatus.CANCELLED, code=reason)
        return len(keys)

    async def cleanup_expired(self) -> List[ExpiredLogin]:
        now = self._clock()
        expired: List[ExpiredLogin] = []
        for key, pending in list(self._pending.items()):
            if pending.expired(now):
                expired.append(
                    ExpiredLogin(pending.owner_id, pending.login_id, pending.phone_masked)
                )
                await self._drop(key, status=LoginStatus.EXPIRED, code="LOGIN_TIMEOUT")
        for key, completed_at in list(self._completed.items()):
            if now - completed_at > 120.0:
                self._completed.pop(key, None)
        return expired

    # -- internals ---------------------------------------------------------
    async def _finalize(self, pending: PendingLogin, user: AuthorizedUser) -> AuthResult:
        account: Optional[dict] = None
        try:
            if self._registrar is not None:
                account = await self._registrar(
                    pending.owner_id,
                    user,
                    pending.phone_masked,
                    AuthMethod.PHONE,
                )
        except Exception as exc:  # noqa: BLE001 - duplicate / DB errors
            key = (pending.owner_id, pending.login_id)
            if type(exc).__name__ == "DuplicateAccountError":
                await self._drop(
                    key, status=LoginStatus.DUPLICATE, code="ACCOUNT_ALREADY_CONNECTED"
                )
                return AuthResult(
                    AuthOutcome.DUPLICATE,
                    AuthState.FAILED,
                    str(exc),
                    login_id=pending.login_id,
                    phone_masked=pending.phone_masked,
                )
            logger.error(
                "account registration failed for owner %s: %s",
                pending.owner_id,
                type(exc).__name__,
            )
            await self._drop(
                key, status=LoginStatus.FAILED, code="ACCOUNT_REGISTRATION_FAILED"
            )
            return AuthResult(
                AuthOutcome.ERROR,
                AuthState.FAILED,
                "Telegram sign-in succeeded, but the account could not be saved. "
                "Please try again.",
                login_id=pending.login_id,
                phone_masked=pending.phone_masked,
            )

        account_id = (account or {}).get("_id")
        account_label = (account or {}).get("label")
        await self._record(
            pending.owner_id,
            status=LoginStatus.SUCCESS,
            error_code=None,
            phone_masked=pending.phone_masked,
            account_id=account_id,
            account_label=account_label,
        )
        key = (pending.owner_id, pending.login_id)
        await self._drop(key, status=None, code=None)
        self._completed[key] = self._clock()
        logger.info(
            "phone login authorized for owner %s (account=%s)",
            pending.owner_id,
            account_id,
        )
        return AuthResult(
            AuthOutcome.AUTHORIZED,
            AuthState.AUTHORIZED,
            "Signed in.",
            login_id=pending.login_id,
            phone_masked=pending.phone_masked,
            account=account,
        )

    async def _cancel_owner_pending(self, owner_id: int, *, code: str) -> None:
        for key, pending in list(self._pending.items()):
            if pending.owner_id == owner_id:
                await self._drop(key, status=LoginStatus.CANCELLED, code=code)

    async def _drop(
        self,
        key: Tuple[int, str],
        *,
        status: Optional[LoginStatus],
        code: Optional[str],
    ) -> None:
        pending = self._pending.pop(key, None)
        if pending is None:
            return
        if status is not None:
            await self._record(
                pending.owner_id,
                status=status,
                error_code=code,
                phone_masked=pending.phone_masked,
            )
        gateway = pending.gateway
        pending.wipe()
        if gateway is not None:
            await _safe_disconnect(gateway)

    async def _record(
        self,
        owner_id: int,
        *,
        status: LoginStatus,
        error_code: Optional[str],
        phone_masked: str,
        account_id: Optional[str] = None,
        account_label: Optional[str] = None,
    ) -> None:
        if self._history is None:
            return
        try:
            await self._history(
                owner_id,
                account_id=account_id,
                account_label=account_label,
                auth_method=AuthMethod.PHONE.value,
                status=status.value,
                error_code=error_code,
                phone_masked=phone_masked,
            )
        except Exception as exc:  # noqa: BLE001 - never break login on audit failure
            logger.error(
                "login history write failed for owner %s: %s",
                owner_id,
                type(exc).__name__,
            )


def _no_pending(login_id: str) -> AuthResult:
    return AuthResult(
        AuthOutcome.NO_PENDING,
        AuthState.IDLE,
        "There is no login in progress. Please start again.",
        login_id=str(login_id),
    )


def _failure_result(
    failure: AuthFailure,
    state: AuthState,
    login_id: str,
    phone_masked: str,
) -> AuthResult:
    return AuthResult(
        failure.outcome,
        state,
        failure.message,
        login_id=str(login_id),
        phone_masked=phone_masked,
        retry_after=failure.retry_after,
    )


async def _safe_disconnect(gateway: Optional[LoginGateway]) -> None:
    if gateway is None:
        return
    try:
        await gateway.disconnect()
    except Exception as exc:  # noqa: BLE001 - best effort
        logger.debug("gateway disconnect failed: %s", safe_code(exc))
