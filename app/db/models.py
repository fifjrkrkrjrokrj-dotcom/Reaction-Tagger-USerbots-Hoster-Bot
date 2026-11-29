"""Small document helpers shared by repositories and services."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Mapping


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utcnow().isoformat(timespec="seconds")


def parse_iso(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


def new_id(prefix: str = "") -> str:
    value = uuid.uuid4().hex
    return f"{prefix}_{value}" if prefix else value


def account_label(number: int) -> str:
    return f"Account {number:02d}"


def account_public(doc: Mapping[str, Any] | None) -> Dict[str, Any] | None:
    """Strip anything that must never reach a chat or a log."""
    if not doc:
        return None
    hidden = {
        "session_string",
        "ciphertext",
        "phone_code_hash",
        "password",
        "otp",
        "code",
    }
    return {key: value for key, value in dict(doc).items() if key not in hidden}


def collection_counts(raw: Mapping[str, int]) -> Dict[str, int]:
    return {str(key): int(value) for key, value in raw.items()}


def chunked(items: Iterable[Any], size: int) -> List[List[Any]]:
    chunk: List[Any] = []
    output: List[List[Any]] = []
    for item in items:
        chunk.append(item)
        if len(chunk) >= size:
            output.append(chunk)
            chunk = []
    if chunk:
        output.append(chunk)
    return output
