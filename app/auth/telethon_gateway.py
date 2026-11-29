"""Telethon implementation of the login gateway.

Security notes:

* ``flood_sleep_threshold=0`` makes Telegram rate limits raise instead of
  silently sleeping for potentially hours.
* Only class names / safe RPC codes are logged.  Codes, passwords, phone numbers
  and session strings never reach the logger.
"""

from __future__ import annotations

import logging
from typing import Optional

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

from app.auth.gateway import AuthorizedUser, NotAuthorizedError, SentCodeInfo

logger = logging.getLogger(__name__)

DEVICE_MODEL = "Reaction Manager"
SYSTEM_VERSION = "1.0"
APP_VERSION = "2.0"


class TelethonLoginGateway:
    """A fresh, isolated Telethon client for one login attempt."""

    def __init__(
        self,
        api_id: int,
        api_hash: str,
        *,
        timeout: int = 20,
    ) -> None:
        self._api_id = int(api_id)
        self._api_hash = str(api_hash)
        self._timeout = int(timeout)
        self._client: Optional[TelegramClient] = None

    @property
    def client(self) -> TelegramClient:
        if self._client is None:
            raise RuntimeError("gateway is not connected")
        return self._client

    async def connect(self) -> None:
        if self._client is None:
            self._client = TelegramClient(
                StringSession(),
                self._api_id,
                self._api_hash,
                connection_retries=1,
                request_retries=2,
                retry_delay=2,
                timeout=self._timeout,
                flood_sleep_threshold=0,
                device_model=DEVICE_MODEL,
                system_version=SYSTEM_VERSION,
                app_version=APP_VERSION,
                lang_code="en",
                system_lang_code="en",
            )
        connected = await self._client.connect()
        if not connected and not self._client.is_connected():
            raise ConnectionError("could not connect to Telegram")

    async def send_code(self, phone: str, *, force_sms: bool = False) -> SentCodeInfo:
        sent = await self.client.send_code_request(phone, force_sms=force_sms)
        code_type = getattr(sent, "type", None)
        length = getattr(code_type, "length", None)
        delivery = type(code_type).__name__ if code_type is not None else None
        next_type = getattr(sent, "next_type", None)
        next_delivery = type(next_type).__name__ if next_type is not None else None
        return SentCodeInfo(
            phone_code_hash=str(sent.phone_code_hash),
            code_length=int(length) if length else None,
            delivery=delivery,
            next_delivery=next_delivery,
            timeout=getattr(sent, "timeout", None),
        )

    async def sign_in_code(
        self, phone: str, code: str, phone_code_hash: str
    ) -> AuthorizedUser:
        try:
            await self.client.sign_in(
                phone=phone, code=code, phone_code_hash=phone_code_hash
            )
        except SessionPasswordNeededError:
            # Bubble up: the state machine switches to the 2FA step.
            raise
        return await self._authorized_user()

    async def sign_in_password(self, password: str) -> AuthorizedUser:
        await self.client.sign_in(password=password)
        return await self._authorized_user()

    async def _authorized_user(self) -> AuthorizedUser:
        me = await self.client.get_me()
        if me is None:
            raise NotAuthorizedError("Telegram did not return an account")
        session_string = StringSession.save(self.client.session)
        if not session_string:
            raise NotAuthorizedError("Telegram did not issue a session")
        return AuthorizedUser(
            user_id=int(me.id),
            username=getattr(me, "username", None),
            first_name=getattr(me, "first_name", None),
            last_name=getattr(me, "last_name", None),
            phone=getattr(me, "phone", None),
            dc_id=getattr(self.client.session, "dc_id", None),
            session_string=session_string,
        )

    async def disconnect(self) -> None:
        client, self._client = self._client, None
        if client is None:
            return
        try:
            await client.disconnect()
        except Exception as exc:  # noqa: BLE001 - best effort cleanup
            logger.debug("login gateway disconnect failed: %s", type(exc).__name__)
