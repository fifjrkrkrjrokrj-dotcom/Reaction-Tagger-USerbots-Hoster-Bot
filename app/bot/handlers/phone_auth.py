"""Interactive phone-number login: phone -> OTP -> optional 2FA."""

from __future__ import annotations

import logging

from aiogram import F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from app.auth.states import AuthOutcome, AuthResult
from app.bot import keyboards, texts
from app.bot.handlers.utils import (
    accounts_view,
    delete_silently,
    edit_or_send,
    refresh_engine,
    safe_answer,
    send_error,
)
from app.bot.states import PhoneFlow
from app.constants import AccountStatus
from app.context import AppContext

logger = logging.getLogger(__name__)

router = Router(name="phone_auth")


def _attempts_line(result: AuthResult) -> str:
    if result.attempts_left is None:
        return ""
    return f"\n\nAttempts left: <b>{result.attempts_left}</b>"


def _otp_text(result: AuthResult) -> str:
    return texts.otp_prompt_text(
        result.phone_masked or "—",
        code_length=result.code_length,
        delivery=result.delivery,
    )


async def _show_success(
    message: Message, state: FSMContext, ctx: AppContext, result: AuthResult
) -> None:
    await state.clear()
    await refresh_engine(ctx)
    account = result.account
    if not account:
        await message.answer(
            texts.error_text(
                "Account not saved",
                "Telegram sign-in succeeded, but the account record is missing.",
            ),
            reply_markup=keyboards.main_menu(),
        )
        return
    text = texts.success_text(account)
    if account.get("status") != AccountStatus.ONLINE.value:
        text += (
            "\n\n⚠️ The session was saved, but the account could not connect yet. "
            "Open <b>VIEW ACCOUNT</b> and press <b>RECONNECT</b>."
        )
    await message.answer(text, reply_markup=keyboards.success(str(account["_id"])))


async def _terminal_error(
    message: Message,
    state: FSMContext,
    ctx: AppContext,
    result: AuthResult,
    title: str = "Login failed",
) -> None:
    await state.clear()
    await message.answer(
        texts.error_text(title, result.message),
        reply_markup=keyboards.login_failed(result.login_id),
    )


@router.callback_query(F.data == "acc:phone")
async def start_phone_login(
    callback: CallbackQuery, state: FSMContext, ctx: AppContext
) -> None:
    owner_id = int(callback.from_user.id)
    await state.clear()
    await ctx.auth.cancel_all(owner_id, reason="SUPERSEDED")
    await state.set_state(PhoneFlow.phone)
    await edit_or_send(
        callback.message, texts.phone_prompt_text(), keyboards.phone_prompt()
    )
    await safe_answer(callback)


@router.message(StateFilter(PhoneFlow.phone))
async def receive_phone(message: Message, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(message.from_user.id)
    raw = message.text or ""
    await delete_silently(message)
    if not raw.strip():
        await send_error(
            message,
            "Phone number required",
            "Send your phone number as text, for example +919876543210.",
            keyboards.phone_prompt(),
        )
        return

    result = await ctx.auth.begin(owner_id, raw)
    if result.outcome == AuthOutcome.CODE_SENT and result.login_id:
        await state.update_data(login_id=result.login_id)
        await state.set_state(PhoneFlow.otp)
        await message.answer(
            _otp_text(result),
            reply_markup=keyboards.otp_prompt(result.login_id),
        )
        return

    if result.outcome == AuthOutcome.INVALID_PHONE:
        await send_error(
            message, "Invalid phone number", result.message, keyboards.phone_prompt()
        )
        return

    # FloodWait / network / configuration errors: no pending login exists.
    await state.clear()
    await message.answer(
        texts.error_text("Could not send code", result.message),
        reply_markup=keyboards.login_failed(result.login_id),
    )


@router.message(StateFilter(PhoneFlow.otp))
async def receive_otp(message: Message, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(message.from_user.id)
    data = await state.get_data()
    login_id = str(data.get("login_id") or "")
    code = message.text or ""
    # Delete before doing any network work so the OTP cannot linger in chat.
    await delete_silently(message)

    if not login_id:
        await state.clear()
        await message.answer(
            texts.error_text("Login expired", "Please start the login again."),
            reply_markup=keyboards.login_failed(),
        )
        return
    if not code.strip():
        await send_error(
            message,
            "OTP required",
            "Send the verification code as a single text message.",
            keyboards.otp_prompt(login_id),
        )
        return

    result = await ctx.auth.submit_code(owner_id, login_id, code)
    code = ""

    if result.outcome == AuthOutcome.AUTHORIZED:
        await _show_success(message, state, ctx, result)
        return

    if result.outcome == AuthOutcome.PASSWORD_REQUIRED:
        await state.set_state(PhoneFlow.password)
        await message.answer(
            texts.password_prompt_text(),
            reply_markup=keyboards.password_prompt(login_id),
        )
        return

    if result.outcome in {AuthOutcome.INVALID_CODE, AuthOutcome.FLOOD_WAIT, AuthOutcome.NETWORK}:
        extra = ""
        if result.retry_after:
            extra = f"\n\nWait <b>{int(result.retry_after)}</b> seconds before retrying."
        await message.answer(
            texts.error_text("OTP verification", result.message + extra + _attempts_line(result)),
            reply_markup=keyboards.otp_prompt(login_id),
        )
        return

    if result.outcome == AuthOutcome.ALREADY_AUTHORIZED:
        await state.clear()
        await message.answer(
            texts.error_text("Already completed", result.message),
            reply_markup=keyboards.main_menu(),
        )
        return

    title = "Login failed"
    if result.outcome == AuthOutcome.DUPLICATE:
        title = "Account already connected"
    elif result.outcome == AuthOutcome.TOO_MANY_ATTEMPTS:
        title = "Too many attempts"
    elif result.outcome == AuthOutcome.CODE_EXPIRED:
        title = "Code expired"
    await _terminal_error(message, state, ctx, result, title)


@router.message(StateFilter(PhoneFlow.password))
async def receive_password(message: Message, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(message.from_user.id)
    data = await state.get_data()
    login_id = str(data.get("login_id") or "")
    password = message.text or ""
    # The password must never remain in chat or in any local variable longer
    # than necessary.  Delete the message before contacting Telegram.
    await delete_silently(message)

    if not login_id:
        await state.clear()
        await message.answer(
            texts.error_text("Login expired", "Please start the login again."),
            reply_markup=keyboards.login_failed(),
        )
        return
    if not password:
        await send_error(
            message,
            "Password required",
            "Send your Telegram two-step verification password as text.",
            keyboards.password_prompt(login_id),
        )
        return

    result = await ctx.auth.submit_password(owner_id, login_id, password)
    password = ""

    if result.outcome == AuthOutcome.AUTHORIZED:
        await _show_success(message, state, ctx, result)
        return

    if result.outcome in {
        AuthOutcome.INVALID_PASSWORD,
        AuthOutcome.FLOOD_WAIT,
        AuthOutcome.NETWORK,
    }:
        extra = ""
        if result.retry_after:
            extra = f"\n\nWait <b>{int(result.retry_after)}</b> seconds before retrying."
        await message.answer(
            texts.error_text(
                "Two-step verification",
                result.message + extra + _attempts_line(result),
            ),
            reply_markup=keyboards.password_prompt(login_id),
        )
        return

    if result.outcome == AuthOutcome.ALREADY_AUTHORIZED:
        await state.clear()
        await message.answer(
            texts.error_text("Already completed", result.message),
            reply_markup=keyboards.main_menu(),
        )
        return

    title = "Two-step verification failed"
    if result.outcome == AuthOutcome.TOO_MANY_ATTEMPTS:
        title = "Too many attempts"
    await _terminal_error(message, state, ctx, result, title)


@router.callback_query(F.data.startswith("auth:resend:"))
async def resend_code(callback: CallbackQuery, state: FSMContext, ctx: AppContext) -> None:
    owner_id = int(callback.from_user.id)
    login_id = callback.data.split(":", 2)[2]
    data = await state.get_data()
    if str(data.get("login_id") or "") != login_id:
        await safe_answer(callback, "This login is no longer active.", alert=True)
        return

    result = await ctx.auth.resend_code(owner_id, login_id)
    if result.outcome == AuthOutcome.CODE_SENT:
        await edit_or_send(
            callback.message, _otp_text(result), keyboards.otp_prompt(login_id)
        )
        await safe_answer(callback, "A new code was requested.")
        return
    if result.outcome == AuthOutcome.FLOOD_WAIT:
        await safe_answer(
            callback,
            f"Telegram rate limit: wait {int(result.retry_after or 0)} seconds.",
            alert=True,
        )
        return
    if result.state.value in {"failed", "expired", "cancelled"}:
        await state.clear()
        await edit_or_send(
            callback.message,
            texts.error_text("Could not resend code", result.message),
            keyboards.login_failed(result.login_id),
        )
        await safe_answer(callback)
        return
    await safe_answer(callback, result.message, alert=True)


@router.callback_query(F.data == "auth:cancel")
async def cancel_phone_step(
    callback: CallbackQuery, state: FSMContext, ctx: AppContext
) -> None:
    owner_id = int(callback.from_user.id)
    await ctx.auth.cancel_all(owner_id, reason="USER_CANCELLED")
    await state.clear()
    text, keyboard = await accounts_view(ctx, owner_id)
    await edit_or_send(callback.message, texts.cancelled_text() + "\n\n" + text, keyboard)
    await safe_answer(callback)


@router.callback_query(F.data.startswith("auth:cancel:"))
async def cancel_login(
    callback: CallbackQuery, state: FSMContext, ctx: AppContext
) -> None:
    owner_id = int(callback.from_user.id)
    login_id = callback.data.split(":", 2)[2]
    await ctx.auth.cancel(owner_id, login_id, reason="USER_CANCELLED")
    await state.clear()
    text, keyboard = await accounts_view(ctx, owner_id)
    await edit_or_send(callback.message, texts.cancelled_text() + "\n\n" + text, keyboard)
    await safe_answer(callback)
