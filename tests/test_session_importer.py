"""Session file and ZIP importer tests."""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path

import pytest
from telethon.crypto import AuthKey
from telethon.sessions import SQLiteSession

from app.sessions.importer import (
    SessionImportError,
    SessionImporter,
    import_file,
    session_from_sqlite,
    session_from_text,
)
from tests.fakes import make_valid_string_session


def test_string_session_import():
    value = make_valid_string_session()
    assert session_from_text(value) == value


def test_json_session_import():
    value = make_valid_string_session()
    for key in ("session", "session_string", "string_session", "string"):
        assert session_from_text(json.dumps({key: value})) == value


@pytest.mark.parametrize(
    "value",
    ["", "not-a-session", "1short", "5" + "A" * 400],
)
def test_invalid_text_is_rejected(value):
    with pytest.raises(SessionImportError):
        session_from_text(value)


def test_json_without_session_is_rejected():
    with pytest.raises(SessionImportError):
        session_from_text('{"foo": "bar"}')


def test_sqlite_session_import(tmp_path: Path):
    path = tmp_path / "account.session"
    session = SQLiteSession(str(path))
    session.set_dc(2, "149.154.167.51", 443)
    session.auth_key = AuthKey(os.urandom(256))
    session.close()

    value = session_from_sqlite(path)
    assert value.startswith("1")

    candidate = import_file(path, name="account.session")
    assert candidate.name == "account.session"
    assert candidate.source == "sqlite"


def test_unsupported_file_type(tmp_path: Path):
    path = tmp_path / "session.py"
    path.write_text("hello", encoding="utf-8")
    with pytest.raises(SessionImportError):
        import_file(path)


def test_zip_imports_valid_entries_and_reports_bad_ones(tmp_path: Path):
    value = make_valid_string_session()
    archive = tmp_path / "sessions.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("nested/good.txt", value)
        zf.writestr("bad.txt", "not a session")
        zf.writestr("notes.md", "ignored")
        zf.writestr("../../traversal.txt", value)

    result = SessionImporter().import_zip(archive, tmp_path / "work")
    names = sorted(candidate.name for candidate in result.candidates)
    assert names == ["good.txt", "traversal.txt"]
    assert any("bad.txt" in error for error in result.errors)
    # Nothing is extracted outside the work directory.
    assert not (tmp_path.parent / "traversal.txt").exists()


def test_zip_without_sessions_is_rejected(tmp_path: Path):
    archive = tmp_path / "empty.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("readme.md", "nothing here")
    with pytest.raises(SessionImportError):
        SessionImporter().import_zip(archive, tmp_path / "work")


def test_zip_entry_limit(tmp_path: Path):
    archive = tmp_path / "many.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for index in range(3):
            zf.writestr(f"{index}.txt", "x")
    with pytest.raises(SessionImportError):
        SessionImporter(max_entries=2).import_zip(archive, tmp_path / "work")


def test_bad_zip_is_rejected(tmp_path: Path):
    archive = tmp_path / "bad.zip"
    archive.write_bytes(b"this is not a zip")
    with pytest.raises(SessionImportError):
        SessionImporter().import_zip(archive, tmp_path / "work")
