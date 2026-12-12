"""Aggregated statistics for the dashboard."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.accounts.manager import AccountManager
from app.constants import AccountStatus
from app.db.repositories import Repositories


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds, 86_400)
    hours, rem = divmod(rem, 3_600)
    minutes, secs = divmod(rem, 60)
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


class StatsService:
    def __init__(
        self,
        repos: Repositories,
        accounts: AccountManager,
        *,
        started_at: Optional[float] = None,
    ) -> None:
        self._repos = repos
        self._accounts = accounts
        self._started_at = started_at or time.monotonic()

    @property
    def uptime_seconds(self) -> float:
        return time.monotonic() - self._started_at

    async def dashboard(self, owner_id: int) -> Dict[str, Any]:
        status_counts = await self._repos.accounts.count_by_status(owner_id)
        total_accounts = sum(status_counts.values())
        online = status_counts.get(AccountStatus.ONLINE.value, 0)
        groups = await self._repos.groups.count(owner_id)
        assignments = await self._repos.assignments.count(owner_id)
        reactions = await self._repos.reaction_history.stats(owner_id)
        failures = await self._repos.reaction_history.failure_reasons(owner_id, 6)
        logins = await self._repos.login_history.stats(owner_id)
        activity = await self._repos.activity_logs.recent(owner_id, 5)
        return {
            "accounts_total": total_accounts,
            "accounts_online": online,
            "accounts_offline": status_counts.get(AccountStatus.OFFLINE.value, 0),
            "accounts_error": status_counts.get(AccountStatus.ERROR.value, 0)
            + status_counts.get(AccountStatus.SESSION_ERROR.value, 0),
            "status_counts": status_counts,
            "groups": groups,
            "assignments": assignments,
            "reactions": reactions,
            "reaction_failures": failures,
            "logins": logins,
            "activity": activity,
            "uptime": format_duration(self.uptime_seconds),
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
