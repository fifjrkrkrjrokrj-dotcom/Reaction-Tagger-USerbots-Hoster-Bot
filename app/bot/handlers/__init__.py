"""Router aggregation."""

from __future__ import annotations

from aiogram import Router

from app.bot.filters.owner import IsOwner
from app.bot.handlers import (
    accounts,
    database,
    fallback,
    groups,
    phone_auth,
    reactions,
    start,
    stats,
)


def build_router(owner_id: int) -> Router:
    root = Router(name="root")
    root.message.filter(IsOwner(owner_id))
    root.callback_query.filter(IsOwner(owner_id))
    root.include_router(start.router)
    root.include_router(accounts.router)
    root.include_router(phone_auth.router)
    root.include_router(groups.router)
    root.include_router(reactions.router)
    root.include_router(stats.router)
    root.include_router(database.router)
    root.include_router(fallback.router)
    return root
