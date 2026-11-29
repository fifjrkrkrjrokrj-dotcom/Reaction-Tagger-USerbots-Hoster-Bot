"""Aiogram FSM state groups."""

from __future__ import annotations

from aiogram.fsm.state import State, StatesGroup


class PhoneFlow(StatesGroup):
    phone = State()
    otp = State()
    password = State()


class SessionUpload(StatesGroup):
    file = State()


class ZipUpload(StatesGroup):
    file = State()


class GroupFlow(StatesGroup):
    add = State()


class ReactionFlow(StatesGroup):
    emojis = State()
    probability = State()
    delay = State()


class DatabaseFlow(StatesGroup):
    restore = State()
