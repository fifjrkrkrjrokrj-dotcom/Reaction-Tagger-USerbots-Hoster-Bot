"""Secret-bearing dataclasses must not leak values through repr()."""

from __future__ import annotations

from app.auth.gateway import AuthorizedUser, SentCodeInfo
from app.sessions.importer import ImportCandidate


def test_authorized_user_repr_hides_phone_and_session() -> None:
    user = AuthorizedUser(
        user_id=1,
        username="tester",
        first_name="Test",
        last_name="User",
        phone="+919876543210",
        dc_id=2,
        session_string="1SECRETSESSIONSTRING",
    )
    text = repr(user)
    assert "1SECRETSESSIONSTRING" not in text
    assert "+919876543210" not in text
    assert "tester" in text


def test_sent_code_and_import_candidate_repr_hide_hashes_and_sessions() -> None:
    info = SentCodeInfo(phone_code_hash="PHONE_CODE_HASH_SECRET")
    assert "PHONE_CODE_HASH_SECRET" not in repr(info)

    candidate = ImportCandidate(
        name="account.txt",
        session_string="1SECRETSESSIONSTRING",
        source="text",
    )
    assert "1SECRETSESSIONSTRING" not in repr(candidate)
    assert "account.txt" in repr(candidate)
