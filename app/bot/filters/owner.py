"""Defence-in-depth owner filter used as a router-level filter."""

from __future__ import annotations

from aiogram.filters import BaseFilter
from aiogram.types import TelegramObject


class IsOwner(BaseFilter):
    def __init__(self, owner_id: int) -> None:
        self._owner_id = int(owner_id)

    async def __call__(
        self, event: TelegramObject, event_from_user=None, **_: object
    ) -> bool:
        return event_from_user is not None and int(event_from_user.id) == self._owner_id
