"""Import Telethon sessions from uploaded files and ZIP archives.

Supported inputs:

* ``.session``   SQLite session created by Telethon
* ``.txt``       a Telethon StringSession (or a file containing one)
* ``.json``      ``{"session": "..."}`` / ``{"session_string": "..."}``
* ``.zip``       a safe archive containing any of the above

Pyrogram sessions are intentionally rejected: this project uses Telethon
MTProto sessions only.
"""

from __future__ import annotations

import json
import logging
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from telethon.sessions import SQLiteSession, StringSession

logger = logging.getLogger(__name__)

_ALLOWED_EXTENSIONS = {".session", ".txt", ".json", ".string"}
_SESSION_RE = re.compile(r"^1[A-Za-z0-9_\-=]{80,}$")


class SessionImportError(ValueError):
    """A file does not contain a usable Telethon session."""


@dataclass
class ImportCandidate:
    name: str
    session_string: str = field(repr=False)
    source: str


@dataclass
class ImportResult:
    candidates: List[ImportCandidate] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def _validate_string(value: str, *, name: str) -> str:
    text = (value or "").strip()
    if not text:
        raise SessionImportError(f"{name}: the file is empty")
    if not _SESSION_RE.match(text):
        raise SessionImportError(
            f"{name}: this is not a Telethon StringSession. "
            "Pyrogram sessions are not supported."
        )
    try:
        session = StringSession(text)
    except Exception as exc:  # noqa: BLE001 - library raises ValueError/struct errors
        raise SessionImportError(f"{name}: invalid Telethon session string") from exc
    if not session.auth_key:
        raise SessionImportError(f"{name}: the session has no authorization key")
    return text


def session_from_text(value: str, *, name: str = "session.txt") -> str:
    text = (value or "").strip()
    if text.startswith("{"):
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise SessionImportError(f"{name}: invalid JSON") from exc
        for key in ("session", "session_string", "string_session", "string"):
            if isinstance(payload, dict) and isinstance(payload.get(key), str):
                return _validate_string(payload[key], name=name)
        raise SessionImportError(f"{name}: JSON does not contain a session string")
    return _validate_string(text, name=name)


def session_from_sqlite(path: Path, *, name: Optional[str] = None) -> str:
    label = name or Path(path).name
    if not Path(path).exists():
        raise SessionImportError(f"{label}: file not found")
    session: Optional[SQLiteSession] = None
    try:
        session = SQLiteSession(str(path))
        if not session.auth_key:
            raise SessionImportError(
                f"{label}: the .session file is not authorized. "
                "Log in with that account first."
            )
        value = StringSession.save(session)
        if not value:
            raise SessionImportError(f"{label}: could not export the session")
        return _validate_string(value, name=label)
    except SessionImportError:
        raise
    except Exception as exc:  # noqa: BLE001 - sqlite / telethon errors
        raise SessionImportError(
            f"{label}: unreadable .session file (not a valid Telethon SQLite session)"
        ) from exc
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass


def import_file(path: Path, *, name: Optional[str] = None) -> ImportCandidate:
    label = name or Path(path).name
    suffix = Path(path).suffix.lower()
    if suffix == ".session":
        return ImportCandidate(label, session_from_sqlite(path, name=label), "sqlite")
    if suffix in {".txt", ".json", ".string"}:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise SessionImportError(f"{label}: could not read the file") from exc
        return ImportCandidate(label, session_from_text(text, name=label), "text")
    raise SessionImportError(
        f"{label}: unsupported file type. Upload .session, .txt, .json or .zip."
    )


class SessionImporter:
    def __init__(
        self,
        *,
        max_entries: int = 100,
        max_file_bytes: int = 5 * 1024 * 1024,
    ) -> None:
        self._max_entries = max(1, int(max_entries))
        self._max_file_bytes = max(1024, int(max_file_bytes))

    # -- single file -------------------------------------------------------
    def import_path(self, path: Path, *, name: Optional[str] = None) -> ImportCandidate:
        return import_file(path, name=name)

    # -- zip ---------------------------------------------------------------
    def import_zip(self, archive: Path, workdir: Path) -> ImportResult:
        result = ImportResult()
        workdir = Path(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(archive) as zf:
                infos = [info for info in zf.infolist() if not info.is_dir()]
                if len(infos) > self._max_entries:
                    raise SessionImportError(
                        f"ZIP contains too many files ({len(infos)}); limit is "
                        f"{self._max_entries}."
                    )
                total = sum(int(info.file_size) for info in infos)
                if total > self._max_file_bytes * 20:
                    raise SessionImportError(
                        "ZIP expands to too much data; refusing to process it."
                    )
                seen = 0
                for info in infos:
                    basename = Path(info.filename.replace("\\", "/")).name
                    suffix = Path(basename).suffix.lower()
                    if suffix not in _ALLOWED_EXTENSIONS:
                        continue
                    if int(info.flag_bits) & 0x1:
                        result.errors.append(f"{basename}: encrypted ZIP entries are not supported")
                        continue
                    if info.file_size > self._max_file_bytes:
                        result.errors.append(f"{basename}: file is too large")
                        continue
                    # Compression-ratio guard against zip bombs.
                    if info.file_size > 1_000_000 and info.compress_size > 0:
                        if info.file_size / info.compress_size > 200:
                            result.errors.append(f"{basename}: suspicious compression ratio")
                            continue
                    seen += 1
                    if seen > self._max_entries:
                        result.errors.append("ZIP entry limit reached; remaining files skipped")
                        break
                    try:
                        payload = zf.read(info)
                    except Exception as exc:  # noqa: BLE001
                        result.errors.append(f"{basename}: could not read entry ({type(exc).__name__})")
                        continue
                    if len(payload) > self._max_file_bytes:
                        result.errors.append(f"{basename}: file is too large")
                        continue
                    temp = workdir / f"import_{seen}{suffix}"
                    try:
                        temp.write_bytes(payload)
                        candidate = import_file(temp, name=basename)
                        result.candidates.append(candidate)
                    except SessionImportError as exc:
                        result.errors.append(str(exc))
                    except OSError:
                        result.errors.append(f"{basename}: temporary write failed")
                    finally:
                        try:
                            temp.unlink(missing_ok=True)
                        except OSError:
                            pass
        except zipfile.BadZipFile as exc:
            raise SessionImportError("The uploaded file is not a valid ZIP archive") from exc
        except OSError as exc:
            raise SessionImportError("Could not read the ZIP archive") from exc

        if not result.candidates and not result.errors:
            raise SessionImportError(
                "The ZIP does not contain any .session, .txt or .json session files"
            )
        return result
