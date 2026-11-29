"""Group management shared by every account type."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from app.accounts.manager import AccountManager
from app.db.repositories import Repositories
from app.db.models import iso_now

logger = logging.getLogger(__name__)

_NUMERIC_RE = re.compile(r"^-?\d+$")


class GroupError(RuntimeError):
    pass


def normalize_group_target(raw: str) -> Any:
    text = (raw or "").strip()
    if not text:
        raise GroupError("Send a group username, invite link or numeric chat id.")
    for prefix in ("https://t.me/", "http://t.me/", "t.me/"):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
            break
    text = text.strip("/")
    if not text:
        raise GroupError("That group link is empty.")
    if text.startswith("joinchat/") or text.startswith("+"):
        raise GroupError(
            "Private invite links cannot be resolved. Add the account to the group "
            "first, then send the group's @username or numeric id."
        )
    if text.startswith("@"):
        return text
    if _NUMERIC_RE.match(text):
        return int(text)
    return text


class GroupManager:
    def __init__(self, repos: Repositories, accounts: AccountManager) -> None:
        self._repos = repos
        self._accounts = accounts

    async def add(
        self, owner_id: int, target: str, *, account_id: Optional[str] = None
    ) -> Dict[str, Any]:
        account = await self._pick_account(owner_id, account_id)
        client = self._accounts.get_runtime(account["_id"])
        if client is None:
            raise GroupError("The selected account is not connected right now.")

        normalized = normalize_group_target(target)
        try:
            info = await client.resolve_chat(normalized)
        except ValueError as exc:
            raise GroupError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - Telegram errors
            logger.warning(
                "group resolve failed for owner %s: %s", owner_id, type(exc).__name__
            )
            raise GroupError(
                "Could not resolve that group. Make sure the account is a member "
                "and send a public @username or numeric chat id."
            ) from exc

        group = await self._repos.groups.upsert(
            owner_id,
            int(info["chat_id"]),
            title=info["title"],
            username=info.get("username"),
            added_by_account=str(account["_id"]),
            peer=info.get("peer"),
        )
        await self._repos.assignments.assign(owner_id, str(account["_id"]), group["_id"])
        await self._log(
            owner_id,
            "group_added",
            f"{info['title']} ({info['chat_id']})",
            {"group_id": group["_id"], "account_id": account["_id"]},
        )
        return group

    async def list(self, owner_id: int) -> List[Dict[str, Any]]:
        return await self._repos.groups.list(owner_id)

    async def get(self, owner_id: int, group_id: str) -> Optional[Dict[str, Any]]:
        return await self._repos.groups.get(owner_id, group_id)

    async def remove(self, owner_id: int, group_id: str) -> bool:
        group = await self._repos.groups.get(owner_id, group_id)
        if group is None:
            return False
        await self._repos.assignments.remove_for_group(group_id)
        await self._repos.reaction_settings.delete_for_group(group_id)
        deleted = await self._repos.groups.delete(owner_id, group_id)
        await self._log(
            owner_id, "group_removed", f"{group.get('title')} ({group.get('chat_id')})"
        )
        return deleted

    async def assign(
        self, owner_id: int, group_id: str, account_id: str
    ) -> None:
        group = await self._repos.groups.get(owner_id, group_id)
        account = await self._repos.accounts.get(owner_id, account_id)
        if group is None or account is None:
            raise GroupError("Group or account not found.")
        await self._repos.assignments.assign(owner_id, account_id, group_id)
        await self._log(
            owner_id,
            "group_assigned",
            f"{account.get('label')} -> {group.get('title')}",
            {"group_id": group_id, "account_id": account_id},
        )

    async def unassign(self, owner_id: int, group_id: str, account_id: str) -> bool:
        group = await self._repos.groups.get(owner_id, group_id)
        if group is None:
            raise GroupError("Group not found.")
        removed = await self._repos.assignments.unassign(account_id, group_id)
        if removed:
            await self._log(
                owner_id,
                "group_unassigned",
                f"{account_id} -> {group.get('title')}",
                {"group_id": group_id, "account_id": account_id},
            )
        return removed

    async def accounts_for_group(
        self, owner_id: int, group_id: str
    ) -> List[Dict[str, Any]]:
        account_ids = await self._repos.assignments.accounts_for_group(group_id)
        result: List[Dict[str, Any]] = []
        for account_id in account_ids:
            account = await self._repos.accounts.get(owner_id, account_id)
            if account is not None:
                result.append(account)
        return result

    async def groups_for_account(
        self, owner_id: int, account_id: str
    ) -> List[Dict[str, Any]]:
        return await self._repos.assignments.groups_for_account(owner_id, account_id)

    async def assign_all_accounts(self, owner_id: int, group_id: str) -> int:
        accounts = await self._repos.accounts.list(owner_id)
        count = 0
        for account in accounts:
            if not account.get("enabled", True):
                continue
            await self._repos.assignments.assign(owner_id, str(account["_id"]), group_id)
            count += 1
        if count:
            await self._log(
                owner_id, "group_assigned_all", f"{count} accounts", {"group_id": group_id}
            )
        return count

    async def _pick_account(
        self, owner_id: int, account_id: Optional[str]
    ) -> Dict[str, Any]:
        if account_id:
            account = await self._repos.accounts.get(owner_id, account_id)
            if account is None:
                raise GroupError("Account not found.")
            return account
        accounts = await self._repos.accounts.list(owner_id)
        for account in accounts:
            if self._accounts.get_runtime(str(account["_id"])) is not None:
                return account
        raise GroupError(
            "No account is online. Add or reconnect an account before adding groups."
        )

    async def _log(
        self, owner_id: int, action: str, detail: str, meta: Optional[dict] = None
    ) -> None:
        try:
            await self._repos.activity_logs.log(owner_id, action, detail, meta)
        except Exception as exc:  # noqa: BLE001
            logger.error("activity log write failed: %s", type(exc).__name__)
