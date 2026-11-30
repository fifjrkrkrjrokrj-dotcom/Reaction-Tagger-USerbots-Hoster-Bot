"""Application entrypoint.

Startup order matters:

1. validate configuration
2. connect to MongoDB Atlas (fail fast, no local fallback)
3. verify indexes and build repositories
4. build services and the encrypted session store
5. start the bot, restore accounts from MongoDB, reconnect sessions
"""

from __future__ import annotations

import asyncio
import dataclasses
import html
import logging
import secrets
import shutil
import sys
import time
from contextlib import suppress
from typing import Optional

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.base import StorageKey
from aiogram.types import BotCommand

from app.accounts.client import TelethonAccountClient
from app.accounts.manager import AccountManager
from app.auth.service import PhoneAuthService
from app.auth.telethon_gateway import TelethonLoginGateway
from app.bot.fsm import build_fsm_storage
from app.bot.handlers import build_router
from app.bot.middlewares.owner import OwnerOnlyMiddleware
from app.config import ConfigError, Settings
from app.context import AppContext
from app.core.crypto import SessionCipher
from app.db.mongo import DatabaseUnavailable, MongoDatabase
from app.db.repositories import Repositories
from app.health import HealthServer
from app.logging_setup import setup_logging
from app.services.backup import BackupService
from app.services.groups import GroupManager
from app.services.reactions import ReactionEngine, ReactionManager
from app.services.stats import StatsService
from app.sessions.importer import SessionImporter
from app.sessions.store import SessionStore

logger = logging.getLogger(__name__)


async def _restore_accounts(ctx: AppContext) -> None:
    try:
        # Connect with a small stagger so 15 sessions do not hit Telegram in the
        # same second.  Retry failures twice before giving up; the periodic
        # health loop will keep retrying afterwards.
        result = await ctx.accounts.connect_all(concurrency=5, stagger=0.2)
        for attempt in range(2):
            if result["failed"] == 0:
                break
            logger.info(
                "retrying %s offline account(s) (attempt %s/2)",
                result["failed"],
                attempt + 1,
            )
            await asyncio.sleep(3.0 * (attempt + 1))
            result = await ctx.accounts.connect_all(
                only_disconnected=True, concurrency=4, stagger=0.2
            )

        await ctx.engine.start()

        accounts = await ctx.accounts.list_accounts(ctx.settings.owner_id)
        online = sum(1 for account in accounts if account.get("status") == "online")
        offline = [
            account for account in accounts if account.get("status") != "online"
        ]
        lines = [
            "🔌 <b>ACCOUNTS RESTORED</b>",
            "",
            f"Database: <code>{ctx.settings.database_name}</code>",
            f"Accounts online: <b>{online}</b> / {len(accounts)}",
            f"Reaction handlers: <b>{ctx.engine.handler_count}</b>",
            f"Groups restored: <b>{await ctx.repos.groups.count(ctx.settings.owner_id)}</b>",
        ]
        if offline:
            labels = ", ".join(
                html.escape(str(account.get("label"))) for account in offline[:10]
            )
            lines.extend(
                [
                    "",
                    f"⚠️ Offline: {labels}",
                    "Use <b>RECONNECT ALL</b> in Accounts, or check their last error.",
                ]
            )
        try:
            await ctx.bot.send_message(ctx.settings.owner_id, "\n".join(lines))
        except Exception as exc:  # noqa: BLE001 - owner may not have started the bot
            logger.debug("startup notification failed: %s", type(exc).__name__)
    except Exception as exc:  # noqa: BLE001 - never crash polling
        logger.error("account restore failed: %s", type(exc).__name__)


async def _account_health_loop(ctx: AppContext) -> None:
    """Keep previously failed/disconnected sessions coming back online."""
    while True:
        try:
            await asyncio.sleep(60)
            if not ctx.settings.auto_connect_on_start:
                continue
            result = await ctx.accounts.connect_all(
                only_disconnected=True, concurrency=4, stagger=0.2
            )
            if result["online"]:
                logger.info(
                    "health check reconnected %s account(s); %s online, %s reaction handler(s)",
                    result["online"],
                    ctx.accounts.online_count(),
                    ctx.engine.handler_count,
                )
                await ctx.engine.refresh()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("account health loop error: %s", type(exc).__name__)


async def _cleanup_loop(ctx: AppContext) -> None:
    """Expire abandoned logins and stale temporary files."""
    while True:
        try:
            await asyncio.sleep(30)
            expired = await ctx.auth.cleanup_expired()
            for item in expired:
                with suppress(Exception):
                    await ctx.bot.send_message(
                        item.owner_id,
                        "⏱ <b>LOGIN TIMED OUT</b>\n\n"
                        f"Phone: <code>{item.phone_masked}</code>\n"
                        "For safety the pending login was cleared. Start again "
                        "with <b>ADD ACCOUNT</b>.",
                    )
                with suppress(Exception):
                    key = StorageKey(
                        bot_id=int(ctx.bot.id),
                        chat_id=int(item.owner_id),
                        user_id=int(item.owner_id),
                    )
                    await ctx.storage.set_state(key, None)
                    await ctx.storage.set_data(key, {})
            _cleanup_temp_files(ctx)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("cleanup loop error: %s", type(exc).__name__)


def _cleanup_temp_files(ctx: AppContext) -> None:
    cutoff = time.time() - 86_400
    try:
        for child in ctx.settings.temp_dir.iterdir():
            try:
                if child.stat().st_mtime < cutoff:
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
            except OSError:
                continue
    except OSError:
        return


async def run() -> None:
    settings = Settings.from_env()
    setup_logging(settings.log_level)
    settings.ensure_directories()
    logger.info(
        "starting Reaction Manager (database=%s, provider=%s)",
        settings.database_name,
        settings.mongo_provider,
    )

    db = MongoDatabase(settings)
    await db.connect()
    await db.ensure_indexes()

    repos = Repositories(db.db)

    # The encryption key is optional.  When it is not supplied we generate one
    # on first start and persist it in MongoDB, so the deployment does not have
    # to manage a separate secret.  Explicit keys always take precedence and are
    # never written to the database.
    encryption_key = settings.session_encryption_key
    if not encryption_key:
        stored = await repos.bot_settings.get("session_encryption_key")
        if isinstance(stored, str) and stored.strip():
            encryption_key = stored.strip()
            logger.warning(
                "SESSION_ENCRYPTION_KEY was not provided; using the key stored in MongoDB."
            )
        else:
            encryption_key = SessionCipher.generate_key()
            await repos.bot_settings.set("session_encryption_key", encryption_key)
            logger.warning(
                "SESSION_ENCRYPTION_KEY was not provided; generated a new key and "
                "stored it in MongoDB (bot_settings.session_encryption_key)."
            )
    settings = dataclasses.replace(settings, session_encryption_key=encryption_key)
    cipher = SessionCipher(settings.session_encryption_key)
    session_store = SessionStore(cipher, repos.sessions)

    def login_gateway() -> TelethonLoginGateway:
        return TelethonLoginGateway(settings.api_id, settings.api_hash)

    def account_client(session_string: str) -> TelethonAccountClient:
        return TelethonAccountClient(session_string, settings.api_id, settings.api_hash)

    accounts = AccountManager(repos, session_store, account_client)
    auth = PhoneAuthService(
        login_gateway,
        registrar=accounts.register_authorized,
        history=repos.login_history.record,
        ttl_seconds=settings.auth_timeout_seconds,
        max_code_attempts=settings.max_code_attempts,
        max_password_attempts=settings.max_password_attempts,
        max_resends=settings.max_resends,
    )
    groups = GroupManager(repos, accounts)
    reaction_manager = ReactionManager(repos, accounts)
    engine = ReactionEngine(reaction_manager, accounts)
    accounts.set_runtime_listener(engine.refresh)
    stats = StatsService(repos, accounts, started_at=time.monotonic())
    backup = BackupService(repos, database_name=settings.database_name)
    importer = SessionImporter(
        max_entries=settings.max_zip_entries,
        max_file_bytes=settings.max_session_file_bytes,
    )
    storage = build_fsm_storage(settings, db.db)

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=storage)
    dp.message.outer_middleware(OwnerOnlyMiddleware(settings.owner_id))
    dp.callback_query.outer_middleware(OwnerOnlyMiddleware(settings.owner_id))
    dp.include_router(build_router(settings.owner_id))

    ctx = AppContext(
        settings=settings,
        db=db,
        repos=repos,
        accounts=accounts,
        auth=auth,
        groups=groups,
        reactions=reaction_manager,
        engine=engine,
        stats=stats,
        backup=backup,
        importer=importer,
        storage=storage,
        bot=bot,
        started_at=time.monotonic(),
    )
    health = HealthServer(db)

    async def on_startup(**_: object) -> None:
        await bot.get_me()
        with suppress(Exception):
            await bot.set_my_commands(
                [
                    BotCommand(command="start", description="Open the dashboard"),
                    BotCommand(command="cancel", description="Cancel the current input"),
                    BotCommand(command="help", description="Help"),
                ]
            )
        await health.start()
        if settings.auto_connect_on_start:
            ctx.startup_task = asyncio.create_task(_restore_accounts(ctx))
        else:
            await engine.start()
        ctx.cleanup_task = asyncio.create_task(_cleanup_loop(ctx))
        ctx.health_task = asyncio.create_task(_account_health_loop(ctx))
        logger.info("bot started for owner %s", settings.owner_id)

    async def on_shutdown(**_: object) -> None:
        for task in (ctx.startup_task, ctx.cleanup_task, ctx.health_task):
            if task is not None and not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        with suppress(Exception):
            await engine.stop()
        with suppress(Exception):
            await accounts.disconnect_all()
        with suppress(Exception):
            await health.stop()
        with suppress(Exception):
            await storage.close()
        with suppress(Exception):
            await db.close()
        logger.info("shutdown complete")

    dp.startup.register(on_startup)
    dp.shutdown.register(on_shutdown)

    @dp.errors()
    async def on_error(event) -> bool:  # type: ignore[no-untyped-def]
        logger.error(
            "unhandled update error: %s",
            type(getattr(event, "exception", None)).__name__,
        )
        return True

    try:
        await dp.start_polling(bot, ctx=ctx)
    finally:
        # start_polling emits shutdown, but this also covers startup failures.
        if db.connected:
            with suppress(Exception):
                await db.close()


def main() -> None:
    try:
        asyncio.run(run())
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    except DatabaseUnavailable as exc:
        print(f"Database error: {exc}", file=sys.stderr)
        raise SystemExit(3) from exc
    except KeyboardInterrupt:
        raise SystemExit(0)


if __name__ == "__main__":
    main()
