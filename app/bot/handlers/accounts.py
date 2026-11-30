"""Account dashboard, session file upload and ZIP upload."""

from __future__ import annotations

import asyncio
import html
import logging
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, List

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.bot import keyboards, texts
from app.bot.handlers.utils import (
    accounts_view,
    delete_silently,
    edit_or_send,
    refresh_engine,
    safe_answer,
    send_error,
)
from app.bot.states import SessionUpload, ZipUpload
from app.constants import AccountStatus, AuthMethod
from app.context import AppContext
from app.db.repositories import DuplicateAccountError
from app.accounts.manager import AccountError
from app.sessions.importer import SessionImportError

logger = logging.getLogger(__name__)

router = Router(name="accounts")

_ALLOWED_SESSION_SUFFIXES = {".session", ".txt", ".json", ".string"}


def _mb(value: int) -> int:
    return max(1, int(value) // (1024 * 1024))


@router.callback_query(F.data == "menu:accounts")
async def show_accounts(callback: CallbackQuery, ctx: AppContext) -> None:
    text, keyboard = await accounts_view(ctx, int(callback.from_user.id))
    await edit_or_send(callback.message, text, keyboard)
    await safe_answer(callback)


@router.callback_query(F.data == "acc:reconnectall")
async def reconnect_all_accounts(callback: CallbackQuery, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    await safe_answer(callback, "Reconnecting all accounts...")
    result = await ctx.accounts.connect_all(concurrency=2, stagger=0.5)
    await refresh_engine(ctx)
    text, keyboard = await accounts_view(ctx, owner_id)
    online = ctx.accounts.online_count()
    summary = (
        f"\n\n🔄 Reconnect finished: <b>{online}</b> online"
        f" · {result['failed']} failed."
    )
    await edit_or_send(callback.message, text + summary, keyboard)


@router.callback_query(F.data == "acc:add")
async def show_add_menu(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    # Navigating back to the add menu abandons any half-finished login so its
    # Telethon client cannot stay connected until the timeout.
    await ctx.auth.cancel_all(int(callback.from_user.id), reason="NAVIGATION")
    await state.clear()
    await edit_or_send(callback.message, texts.add_account_text(), keyboards.add_account_menu())
    await safe_answer(callback)


@router.callback_query(F.data.startswith("acc:view:"))
async def view_account(callback: CallbackQuery, ctx: AppContext) -> None:
    account_id = callback.data.split(":", 2)[2]
    account = await ctx.accounts.get_account(int(callback.from_user.id), account_id)
    if account is None:
        await safe_answer(callback, "Account not found.", alert=True)
        return
    await edit_or_send(
        callback.message,
        texts.account_detail_text(account),
        keyboards.account_detail(account_id),
    )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("acc:reconnect:"))
async def reconnect_account(callback: CallbackQuery, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    account_id = callback.data.split(":", 2)[2]
    account = await ctx.accounts.get_account(owner_id, account_id)
    if account is None:
        await safe_answer(callback, "Account not found.", alert=True)
        return
    ok = await ctx.accounts.connect_account(account)
    await refresh_engine(ctx)
    fresh = await ctx.accounts.get_account(owner_id, account_id)
    if fresh is not None:
        await edit_or_send(
            callback.message,
            texts.account_detail_text(fresh),
            keyboards.account_detail(account_id),
        )
    await safe_answer(
        callback,
        "Account is online." if ok else "Reconnect failed. Check the account details.",
        alert=not ok,
    )


@router.callback_query(F.data.startswith("acc:del:"))
async def confirm_delete_account(callback: CallbackQuery, ctx: AppContext) -> None:
    account_id = callback.data.split(":", 2)[2]
    account = await ctx.accounts.get_account(int(callback.from_user.id), account_id)
    if account is None:
        await safe_answer(callback, "Account not found.", alert=True)
        return
    await edit_or_send(
        callback.message,
        texts.delete_confirm_text("account", str(account.get("label"))),
        keyboards.confirm_delete("acc", account_id),
    )
    await safe_answer(callback)


@router.callback_query(F.data.startswith("acc:delok:"))
async def delete_account(callback: CallbackQuery, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    account_id = callback.data.split(":", 2)[2]
    deleted = await ctx.accounts.delete_account(owner_id, account_id)
    await refresh_engine(ctx)
    text, keyboard = await accounts_view(ctx, owner_id)
    await edit_or_send(callback.message, text, keyboard)
    await safe_answer(callback, "Account removed." if deleted else "Account not found.")


# ---------------------------------------------------------------------------
# Session file upload
# ---------------------------------------------------------------------------
@router.callback_query(F.data == "acc:session")
async def ask_session_file(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await ctx.auth.cancel_all(int(callback.from_user.id), reason="NAVIGATION")
    await state.clear()
    await state.set_state(SessionUpload.file)
    await edit_or_send(
        callback.message,
        texts.session_prompt_text(_mb(ctx.settings.max_session_file_bytes)),
        keyboards.upload_prompt("session"),
    )
    await safe_answer(callback)


@router.message(StateFilter(SessionUpload.file), F.document)
async def upload_session_file(
    message: Message, state: FSMContext, ctx: AppContext
) -> None:
    owner_id = int(message.from_user.id)
    document = message.document
    if document is None:
        return
    if document.file_size and document.file_size > ctx.settings.max_session_file_bytes:
        await send_error(
            message,
            "File too large",
            f"The maximum session file size is {_mb(ctx.settings.max_session_file_bytes)} MB.",
            keyboards.upload_prompt("session"),
        )
        return

    filename = document.file_name or "session.session"
    suffix = Path(filename).suffix.lower()
    if not suffix:
        suffix = ".session"
    if suffix not in _ALLOWED_SESSION_SUFFIXES:
        await send_error(
            message,
            "Unsupported file",
            "Upload a .session, .txt or .json Telethon session file.",
            keyboards.upload_prompt("session"),
        )
        return

    path = ctx.settings.temp_dir / f"upload_{uuid.uuid4().hex}{suffix}"
    try:
        await ctx.bot.download(document, destination=path)
        await delete_silently(message)
        if not path.exists() or path.stat().st_size == 0:
            raise SessionImportError("The uploaded file is empty.")
        if path.stat().st_size > ctx.settings.max_session_file_bytes:
            raise SessionImportError("The uploaded file is too large.")

        candidate = await asyncio.to_thread(
            ctx.importer.import_path, path, name=filename
        )
        account = await ctx.accounts.add_from_session_string(
            owner_id,
            candidate.session_string,
            AuthMethod.SESSION,
            source=candidate.name,
        )
        await refresh_engine(ctx)
        await state.clear()
        await message.answer(
            texts.success_text(account),
            reply_markup=keyboards.success(str(account["_id"])),
        )
    except SessionImportError as exc:
        await send_error(
            message,
            "Session import failed",
            str(exc),
            keyboards.upload_prompt("session"),
        )
    except DuplicateAccountError as exc:
        await state.clear()
        await send_error(
            message,
            "Account already connected",
            str(exc),
            keyboards.add_account_menu(),
        )
    except AccountError as exc:
        await send_error(
            message,
            "Session verification failed",
            str(exc),
            keyboards.upload_prompt("session"),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("session upload failed: %s", type(exc).__name__)
        await send_error(
            message,
            "Upload failed",
            "The session could not be processed. Please try again.",
            keyboards.upload_prompt("session"),
        )
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


@router.message(StateFilter(SessionUpload.file))
async def session_upload_wrong_input(message: Message, ctx: AppContext) -> None:
    await send_error(
        message,
        "Send a document",
        "Please send the session as a document, not as text.",
        keyboards.upload_prompt("session"),
    )


# ---------------------------------------------------------------------------
# Session ZIP upload
# ---------------------------------------------------------------------------
@router.callback_query(F.data == "acc:zip")
async def ask_zip_file(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    await ctx.auth.cancel_all(int(callback.from_user.id), reason="NAVIGATION")
    await state.clear()
    await state.set_state(ZipUpload.file)
    await edit_or_send(
        callback.message,
        texts.zip_prompt_text(_mb(ctx.settings.max_zip_bytes)),
        keyboards.upload_prompt("zip"),
    )
    await safe_answer(callback)


@router.message(StateFilter(ZipUpload.file), F.document)
async def upload_zip_file(message: Message, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(message.from_user.id)
    document = message.document
    if document is None:
        return
    filename = document.file_name or "sessions.zip"
    if not filename.lower().endswith(".zip"):
        await send_error(
            message,
            "Not a ZIP",
            "Please upload a .zip archive containing session files.",
            keyboards.upload_prompt("zip"),
        )
        return
    if document.file_size and document.file_size > ctx.settings.max_zip_bytes:
        await send_error(
            message,
            "Archive too large",
            f"The maximum ZIP size is {_mb(ctx.settings.max_zip_bytes)} MB.",
            keyboards.upload_prompt("zip"),
        )
        return

    archive = ctx.settings.temp_dir / f"upload_{uuid.uuid4().hex}.zip"
    workdir = ctx.settings.temp_dir / f"zip_{uuid.uuid4().hex}"
    try:
        await ctx.bot.download(document, destination=archive)
        await delete_silently(message)
        if not archive.exists() or archive.stat().st_size == 0:
            raise SessionImportError("The uploaded archive is empty.")
        if archive.stat().st_size > ctx.settings.max_zip_bytes:
            raise SessionImportError("The uploaded archive is too large.")

        result = await asyncio.to_thread(ctx.importer.import_zip, archive, workdir)
        successes: List[Dict[str, Any]] = []
        skipped: List[str] = []
        failed: List[str] = [str(err) for err in result.errors]

        for candidate in result.candidates:
            try:
                account = await ctx.accounts.add_from_session_string(
                    owner_id,
                    candidate.session_string,
                    AuthMethod.ZIP,
                    source=f"{candidate.name} (zip)",
                )
                successes.append(account)
            except DuplicateAccountError as exc:
                skipped.append(f"{candidate.name}: {exc}")
            except AccountError as exc:
                failed.append(f"{candidate.name}: {exc}")
            except Exception as exc:  # noqa: BLE001
                logger.warning("zip session failed: %s", type(exc).__name__)
                failed.append(f"{candidate.name}: could not be verified")

        await refresh_engine(ctx)
        await state.clear()

        if len(successes) == 1 and not failed and not skipped:
            await message.answer(
                texts.success_text(successes[0]),
                reply_markup=keyboards.success(str(successes[0]["_id"])),
            )
            return

        lines = ["📦 <b>SESSION ZIP IMPORT</b>", "━━━━━━━━━━━━━━━━━━", ""]
        lines.append(f"✅ Connected: <b>{len(successes)}</b>")
        for account in successes:
            username = f" · @{html.escape(str(account.get('username')))}" if account.get("username") else ""
            lines.append(f"• {html.escape(str(account.get('label')))} — {username}")
        if skipped:
            lines.append("")
            lines.append(f"⏭ Already connected: <b>{len(skipped)}</b>")
            for item in skipped[:10]:
                lines.append(f"• {html.escape(item)}")
        if failed:
            lines.append("")
            lines.append(f"❌ Failed: <b>{len(failed)}</b>")
            for item in failed[:10]:
                lines.append(f"• {html.escape(item)}")
        if not successes:
            lines.append("")
            lines.append("No new accounts were added.")
        await message.answer(
            "\n".join(lines),
            reply_markup=keyboards.add_account_menu() if not successes else keyboards.main_menu(),
        )
    except SessionImportError as exc:
        await send_error(
            message,
            "ZIP import failed",
            str(exc),
            keyboards.upload_prompt("zip"),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("zip upload failed: %s", type(exc).__name__)
        await send_error(
            message,
            "Upload failed",
            "The archive could not be processed. Please try again.",
            keyboards.upload_prompt("zip"),
        )
    finally:
        try:
            archive.unlink(missing_ok=True)
        except OSError:
            pass
        shutil.rmtree(workdir, ignore_errors=True)


@router.message(StateFilter(ZipUpload.file))
async def zip_upload_wrong_input(message: Message, ctx: AppContext) -> None:
    await send_error(
        message,
        "Send a ZIP",
        "Please send the archive as a .zip document.",
        keyboards.upload_prompt("zip"),
    )
