"""Database status, information, backup and restore handlers."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from app.bot import keyboards, texts
from app.bot.handlers.utils import (
    delete_silently,
    edit_or_send,
    refresh_engine,
    safe_answer,
    send_error,
)
from app.bot.states import DatabaseFlow
from app.context import AppContext
from app.core.crypto import parse_key_fingerprint
from app.services.backup import BackupError

logger = logging.getLogger(__name__)

router = Router(name="database")

_MAX_RESTORE_BYTES = 20 * 1024 * 1024


def _key_fingerprint(ctx: AppContext) -> str:
    return parse_key_fingerprint(ctx.settings.session_encryption_key) or "unknown"


async def _status_text(ctx: AppContext) -> str:
    health = await ctx.db.health()
    counts = await ctx.db.collection_counts()
    return texts.db_status_text(health, counts, _key_fingerprint(ctx))


@router.callback_query(F.data == "menu:db")
async def show_database(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await state.clear()
    text = await _status_text(ctx)
    await edit_or_send(callback.message, text, keyboards.database_menu())
    await safe_answer(callback)


@router.callback_query(F.data == "db:check")
async def check_connection(callback: CallbackQuery, ctx: AppContext) -> None:
    health = await ctx.db.health()
    counts = await ctx.db.collection_counts()
    await edit_or_send(
        callback.message,
        texts.db_status_text(health, counts, _key_fingerprint(ctx)),
        keyboards.database_menu(),
    )
    if health.get("connected"):
        await safe_answer(callback, f"Connected in {health.get('latency_ms')} ms.")
    else:
        await safe_answer(callback, "MongoDB is not reachable.", alert=True)


@router.callback_query(F.data == "db:info")
async def database_info(callback: CallbackQuery, ctx: AppContext) -> None:
    await safe_answer(callback, "Loading database info…")
    try:
        info = await ctx.db.server_info()
    except Exception as exc:  # noqa: BLE001
        logger.warning("database info failed: %s", type(exc).__name__)
        await safe_answer(callback, "Could not read database info.", alert=True)
        return
    await edit_or_send(
        callback.message,
        texts.db_info_text(info, _key_fingerprint(ctx)),
        keyboards.database_info_menu(),
    )


@router.callback_query(F.data == "db:backup")
async def backup_database(callback: CallbackQuery, ctx: AppContext) -> None:
    await safe_answer(callback, "Creating backup…")
    try:
        counts = await ctx.db.collection_counts()
        data = await ctx.backup.export()
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        await ctx.bot.send_document(
            callback.from_user.id,
            BufferedInputFile(
                data, filename=f"reaction-manager-backup-{stamp}.json"
            ),
            caption=texts.backup_caption(counts),
        )
        try:
            await ctx.repos.activity_logs.log(
                int(callback.from_user.id), "backup_sent", f"{len(data)} bytes"
            )
        except Exception:  # noqa: BLE001
            pass
    except Exception as exc:  # noqa: BLE001
        logger.warning("backup failed: %s", type(exc).__name__)
        await safe_answer(callback, "Backup failed. Check the logs.", alert=True)


@router.callback_query(F.data == "db:restore")
async def ask_restore(callback: CallbackQuery, ctx: AppContext) -> None:
    await edit_or_send(
        callback.message,
        "📥 <b>RESTORE DATABASE</b>\n\n"
        "Upload a backup JSON created by this bot. Existing records with the "
        "same IDs are replaced; other records are kept.\n\n"
        "Encrypted sessions require the same <code>SESSION_ENCRYPTION_KEY</code>.",
        keyboards.restore_confirm(),
    )
    await safe_answer(callback)


@router.callback_query(F.data == "db:restore_confirm")
async def restore_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await state.set_state(DatabaseFlow.restore)
    await edit_or_send(
        callback.message,
        "📥 <b>RESTORE DATABASE</b>\n\n"
        "Send the backup <code>.json</code> file as a document (max 20 MB).",
        keyboards.restore_prompt(),
    )
    await safe_answer(callback)


@router.message(StateFilter(DatabaseFlow.restore), F.document)
async def restore_document(message: Message, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(message.from_user.id)
    document = message.document
    if document is None:
        return
    if document.file_size and document.file_size > _MAX_RESTORE_BYTES:
        await send_error(
            message,
            "Backup too large",
            "The maximum backup size is 20 MB.",
            keyboards.restore_prompt(),
        )
        return
    filename = document.file_name or "backup.json"
    path = ctx.settings.temp_dir / f"restore_{uuid.uuid4().hex}.json"
    try:
        await ctx.bot.download(document, destination=path)
        await delete_silently(message)
        raw = await asyncio.to_thread(path.read_bytes)
        counts = await ctx.backup.restore(raw, owner_id=owner_id)
        await state.clear()
        await message.answer(texts.restore_result_text(counts))
        try:
            await ctx.accounts.connect_all()
            await refresh_engine(ctx)
            reconnect_note = (
                "🔌 Account reconnection finished. Open <b>ACCOUNTS</b> to check status."
            )
        except Exception as exc:  # noqa: BLE001 - restore already succeeded
            logger.warning("post-restore reconnect failed: %s", type(exc).__name__)
            reconnect_note = (
                "🔌 Restore completed, but account reconnection is still pending. "
                "Open <b>ACCOUNTS</b> and reconnect if needed."
            )
        await message.answer(reconnect_note, reply_markup=keyboards.main_menu())
    except BackupError as exc:
        await send_error(
            message, "Restore failed", str(exc), keyboards.restore_prompt()
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("restore failed: %s", type(exc).__name__)
        await send_error(
            message,
            "Restore failed",
            "The backup could not be restored. Please check the file.",
            keyboards.restore_prompt(),
        )
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


@router.message(StateFilter(DatabaseFlow.restore))
async def restore_wrong_input(message: Message, ctx: AppContext) -> None:
    await send_error(
        message,
        "Send the backup",
        "Please send the backup JSON as a document.",
        keyboards.restore_prompt(),
    )
