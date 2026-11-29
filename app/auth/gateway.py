"""Transport-neutral contract used by the phone authentication state machine."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol


class NotAuthorizedError(RuntimeError):
    """The gateway finished sign-in but Telegram did not return an account."""


@dataclass(frozen=True)
class SentCodeInfo:
    phone_code_hash: str = field(repr=False)
    code_length: Optional[int] = None
    delivery: Optional[str] = None
    next_delivery: Optional[str] = None
    timeout: Optional[int] = None


@dataclass(frozen=True)
class AuthorizedUser:
    user_id: int
    username: Optional[str]
    first_name: Optional[str]
    last_name: Optional[str]
    phone: Optional[str] = field(repr=False)
    dc_id: Optional[int]
    session_string: str = field(repr=False)


class LoginGateway(Protocol):
    async def connect(self) -> None: ...

    async def send_code(self, phone: str, *, force_sms: bool = False) -> SentCodeInfo: ...

    async def sign_in_code(
        self, phone: str, code: str, phone_code_hash: str
    ) -> AuthorizedUser: ...

    async def sign_in_password(self, password: str) -> AuthorizedUser: ...

    async def disconnect(self) -> None: ...
