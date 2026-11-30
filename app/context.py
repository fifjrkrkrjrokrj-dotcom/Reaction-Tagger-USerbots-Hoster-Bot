"""Application service container passed to every handler."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from aiogram import Bot
from aiogram.fsm.storage.base import BaseStorage

from app.accounts.manager import AccountManager
from app.auth.service import PhoneAuthService
from app.config import Settings
from app.db.mongo import MongoDatabase
from app.db.repositories import Repositories
from app.services.backup import BackupService
from app.services.groups import GroupManager
from app.services.reactions import ReactionEngine, ReactionManager
from app.services.stats import StatsService
from app.sessions.importer import SessionImporter


@dataclass
class AppContext:
    settings: Settings
    db: MongoDatabase
    repos: Repositories
    accounts: AccountManager
    auth: PhoneAuthService
    groups: GroupManager
    reactions: ReactionManager
    engine: ReactionEngine
    stats: StatsService
    backup: BackupService
    importer: SessionImporter
    storage: BaseStorage
    bot: Bot
    started_at: float = field(default_factory=time.monotonic)
    startup_task: Any = None
    cleanup_task: Any = None
    health_task: Any = None
