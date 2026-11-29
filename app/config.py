"""Environment driven application configuration.

All credentials come from the environment (``.env`` is supported).  Nothing is
hard-coded and the process refuses to start with missing or placeholder values,
so a misconfigured deployment can never silently run against an empty database.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

try:  # python-dotenv is a hard requirement, but keep import errors readable
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - dependency guard
    load_dotenv = None  # type: ignore[assignment]


class ConfigError(RuntimeError):
    """Raised when the environment is not usable."""


_DB_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_PLACEHOLDER_PREFIXES = ("your_", "your-", "changeme", "replace_me", "xxxx")


def _is_placeholder(value: str) -> bool:
    lowered = value.strip().lower()
    return not lowered or lowered.startswith(_PLACEHOLDER_PREFIXES) or lowered in {
        "none",
        "null",
        "todo",
    }


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value or _is_placeholder(value):
        raise ConfigError(
            f"{name} is missing or still contains a placeholder. "
            "Copy .env.example to .env and fill in real values."
        )
    return value


def _int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        if default < minimum:
            raise ConfigError(f"{name} is required (must be >= {minimum}).")
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


def _float(name: str, default: float, *, minimum: float = 0.0) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        if default < minimum:
            raise ConfigError(f"{name} is required (must be >= {minimum}).")
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on", "y"}


@dataclass(frozen=True)
class Settings:
    # --- Telegram bot / owner -------------------------------------------------
    bot_token: str
    owner_id: int
    api_id: int
    api_hash: str

    # --- MongoDB Atlas --------------------------------------------------------
    mongo_url: str
    database_name: str

    # --- Security -------------------------------------------------------------
    session_encryption_key: str
    redis_url: Optional[str]

    # --- Authentication -------------------------------------------------------
    auth_timeout_seconds: float
    max_code_attempts: int
    max_password_attempts: int
    max_resends: int

    # --- Uploads / storage ----------------------------------------------------
    data_dir: Path
    max_session_file_bytes: int
    max_zip_bytes: int
    max_zip_entries: int

    # --- Runtime --------------------------------------------------------------
    log_level: str
    auto_connect_on_start: bool
    fsm_ttl_seconds: int

    @classmethod
    def from_env(cls, *, load_file: bool = True) -> "Settings":
        if load_file and load_dotenv is not None:
            load_dotenv(override=False)

        bot_token = _required("BOT_TOKEN")
        api_hash = _required("API_HASH")
        mongo_url = _required("MONGO_URL")
        # The key is optional.  When it is omitted the bot generates one on
        # first start and stores it in MongoDB, so deployments do not have to
        # manage a separate secret.  Setting it explicitly is still recommended
        # for production because the key then never lives in the database.
        encryption_key = os.getenv("SESSION_ENCRYPTION_KEY", "").strip()
        if encryption_key and _is_placeholder(encryption_key):
            raise ConfigError(
                "SESSION_ENCRYPTION_KEY is still a placeholder. "
                "Leave it empty for auto-generation or set a real key."
            )
        if encryption_key and len(encryption_key) < 16:
            raise ConfigError(
                "SESSION_ENCRYPTION_KEY is too short. Use at least 32 random "
                "characters, or leave it empty for auto-generation."
            )
        database_name = os.getenv(
            "DATABASE_NAME", "telegram_reaction_manager"
        ).strip()

        if not (mongo_url.startswith("mongodb://") or mongo_url.startswith("mongodb+srv://")):
            raise ConfigError("MONGO_URL must start with mongodb:// or mongodb+srv://")
        if not _DB_NAME_RE.match(database_name):
            raise ConfigError(
                "DATABASE_NAME may only contain letters, digits, '_' and '-' (max 64 chars)."
            )

        owner_id = _int("OWNER_ID", 0, minimum=1)
        api_id = _int("API_ID", 0, minimum=1)

        data_dir = Path(os.getenv("DATA_DIR", "data")).expanduser()
        redis_url = os.getenv("REDIS_URL", "").strip() or None

        return cls(
            bot_token=bot_token,
            owner_id=owner_id,
            api_id=api_id,
            api_hash=api_hash,
            mongo_url=mongo_url,
            database_name=database_name,
            session_encryption_key=encryption_key,
            redis_url=redis_url,
            auth_timeout_seconds=_float("AUTH_TIMEOUT_SECONDS", 600.0, minimum=60.0),
            max_code_attempts=_int("MAX_CODE_ATTEMPTS", 3, minimum=1),
            max_password_attempts=_int("MAX_PASSWORD_ATTEMPTS", 3, minimum=1),
            max_resends=_int("MAX_RESENDS", 3, minimum=0),
            data_dir=data_dir,
            max_session_file_bytes=_int(
                "MAX_SESSION_FILE_BYTES", 5 * 1024 * 1024, minimum=1024
            ),
            # Telegram Bot API downloads are capped at 20 MB, so the default
            # stays below that limit.  Larger archives can be configured, but
            # they will need a local Bot API server.
            max_zip_bytes=_int("MAX_ZIP_BYTES", 20 * 1024 * 1024, minimum=1024),
            max_zip_entries=_int("MAX_ZIP_ENTRIES", 100, minimum=1),
            log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
            auto_connect_on_start=_bool("AUTO_CONNECT_ON_START", True),
            fsm_ttl_seconds=_int("FSM_TTL_SECONDS", 86_400, minimum=60),
        )

    # -- convenience -----------------------------------------------------------
    @property
    def temp_dir(self) -> Path:
        return self.data_dir / "tmp"

    @property
    def mongo_host(self) -> str:
        """Host part of the Mongo URL, safe to show in the admin panel."""
        rest = self.mongo_url.split("://", 1)[-1]
        host = rest.split("@")[-1].split("/", 1)[0]
        return host.split("?", 1)[0]

    @property
    def mongo_provider(self) -> str:
        host = self.mongo_host.lower()
        if "mongodb.net" in host or self.mongo_url.startswith("mongodb+srv://"):
            return "MongoDB Atlas"
        return "MongoDB"

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.temp_dir.mkdir(parents=True, exist_ok=True)
