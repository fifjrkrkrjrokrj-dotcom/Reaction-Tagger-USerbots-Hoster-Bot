"""Phone / OTP / 2FA state machine tests.

These cover the required Telegram scenarios without touching the network.
"""

from __future__ import annotations

import pytest
from telethon.errors import (
    FloodWaitError,
    PhoneCodeExpiredError,
    PhoneNumberBannedError,
    PhoneNumberInvalidError,
)

from app.auth.service import PhoneAuthService
from app.auth.states import AuthOutcome, AuthState
from app.constants import AuthMethod, LoginStatus
from tests.fakes import (
    AuthScenario,
    FakeLoginGateway,
    RecordingHistory,
    RecordingRegistrar,
)


def make_service(
    scenario: AuthScenario,
    *,
    registrar: RecordingRegistrar | None = None,
    history: RecordingHistory | None = None,
    ttl_seconds: float = 600.0,
    max_code: int = 3,
    max_password: int = 3,
    max_resends: int = 3,
    clock=None,
):
    gateways = []

    def factory():
        gateway = FakeLoginGateway(scenario)
        gateways.append(gateway)
        return gateway

    kwargs = {}
    if clock is not None:
        kwargs["clock"] = clock
    service = PhoneAuthService(
        factory,
        registrar=registrar or RecordingRegistrar(),
        history=history or RecordingHistory(),
        ttl_seconds=ttl_seconds,
        max_code_attempts=max_code,
        max_password_attempts=max_password,
        max_resends=max_resends,
        **kwargs,
    )
    return service, gateways


@pytest.mark.asyncio
async def test_success_without_2fa():
    scenario = AuthScenario()
    registrar = RecordingRegistrar()
    history = RecordingHistory()
    service, gateways = make_service(scenario, registrar=registrar, history=history)

    sent = await service.begin(1, "+919876543210")
    assert sent.outcome is AuthOutcome.CODE_SENT
    assert sent.phone_masked == "+91XXXXXXXXXX"
    assert sent.login_id
    assert len(gateways) == 1
    assert gateways[0].connected is True

    result = await service.submit_code(1, sent.login_id, "00123")
    assert result.outcome is AuthOutcome.AUTHORIZED
    assert result.account is not None
    assert result.account["tg_user_id"] == scenario.user_id
    assert gateways[0].code_attempts == ["00123"]
    assert gateways[0].disconnected is True
    assert service.has_pending(1) is False

    assert registrar.calls[0]["method"] is AuthMethod.PHONE
    assert registrar.calls[0]["phone_masked"] == "+91XXXXXXXXXX"
    assert history.entries[-1]["status"] == LoginStatus.SUCCESS.value
    assert history.entries[-1]["account_id"] == result.account["_id"]
    assert "00123" not in history.values_as_text()


@pytest.mark.asyncio
async def test_2fa_wrong_password_then_success():
    scenario = AuthScenario(require_2fa=True)
    registrar = RecordingRegistrar()
    history = RecordingHistory()
    service, gateways = make_service(scenario, registrar=registrar, history=history)

    sent = await service.begin(1, "+919876543210")
    result = await service.submit_code(1, sent.login_id, "00123")
    assert result.outcome is AuthOutcome.PASSWORD_REQUIRED
    assert result.state is AuthState.AWAITING_PASSWORD
    assert service.state_of(1, sent.login_id) is AuthState.AWAITING_PASSWORD

    wrong = await service.submit_password(1, sent.login_id, "wrong password")
    assert wrong.outcome is AuthOutcome.INVALID_PASSWORD
    assert wrong.attempts_left == 2
    assert service.has_pending(1) is True

    good = await service.submit_password(1, sent.login_id, scenario.password)
    assert good.outcome is AuthOutcome.AUTHORIZED
    assert good.account is not None
    assert gateways[0].disconnected is True
    assert scenario.password not in history.values_as_text()
    assert "wrong password" not in history.values_as_text()


@pytest.mark.asyncio
async def test_incorrect_otp_then_success():
    scenario = AuthScenario()
    history = RecordingHistory()
    service, gateways = make_service(scenario, history=history)

    sent = await service.begin(1, "+919876543210")
    wrong = await service.submit_code(1, sent.login_id, "99999")
    assert wrong.outcome is AuthOutcome.INVALID_CODE
    assert wrong.attempts_left == 2
    assert service.has_pending(1) is True

    good = await service.submit_code(1, sent.login_id, "00123")
    assert good.outcome is AuthOutcome.AUTHORIZED
    assert len(gateways) == 1


@pytest.mark.asyncio
async def test_expired_code_is_terminal():
    scenario = AuthScenario(code_error=PhoneCodeExpiredError(request=None))
    history = RecordingHistory()
    service, gateways = make_service(scenario, history=history)

    sent = await service.begin(1, "+919876543210")
    result = await service.submit_code(1, sent.login_id, "00123")
    assert result.outcome is AuthOutcome.CODE_EXPIRED
    assert result.terminal is True
    assert service.has_pending(1) is False
    assert gateways[0].disconnected is True
    assert history.entries[-1]["error_code"] == "PHONE_CODE_EXPIRED"


@pytest.mark.asyncio
async def test_cancel_clears_pending_and_history_is_safe():
    scenario = AuthScenario()
    history = RecordingHistory()
    service, gateways = make_service(scenario, history=history)

    sent = await service.begin(1, "+919876543210")
    assert await service.cancel(1, sent.login_id) is True
    assert service.has_pending(1) is False
    assert gateways[0].disconnected is True
    assert history.entries[-1]["status"] == LoginStatus.CANCELLED.value

    after = await service.submit_code(1, sent.login_id, "00123")
    assert after.outcome is AuthOutcome.NO_PENDING
    assert "00123" not in history.values_as_text()


@pytest.mark.asyncio
async def test_network_error_keeps_login_alive_then_recovers():
    scenario = AuthScenario(code_error=ConnectionError("offline"))
    service, gateways = make_service(scenario)

    sent = await service.begin(1, "+919876543210")
    failed = await service.submit_code(1, sent.login_id, "00123")
    assert failed.outcome is AuthOutcome.NETWORK
    assert service.has_pending(1) is True

    scenario.code_error = None
    recovered = await service.submit_code(1, sent.login_id, "00123")
    assert recovered.outcome is AuthOutcome.AUTHORIZED
    assert gateways[0].disconnected is True


@pytest.mark.asyncio
async def test_two_owners_are_isolated_and_sequential():
    scenario_a = AuthScenario(user_id=111, code="11111", session_string="session-a")
    scenario_b = AuthScenario(user_id=222, code="22222", session_string="session-b")
    history = RecordingHistory()
    gateways = []

    def factory():
        gateway = FakeLoginGateway(scenario_a if not gateways else scenario_b)
        gateways.append(gateway)
        return gateway

    service = PhoneAuthService(
        factory,
        registrar=RecordingRegistrar(),
        history=history,
    )
    a = await service.begin(1, "+919876543210")
    b = await service.begin(2, "+919876543211")
    assert a.login_id != b.login_id
    assert len(gateways) == 2

    # Owner 1's code does not authorize owner 2's login.
    result_a = await service.submit_code(1, a.login_id, "11111")
    assert result_a.outcome is AuthOutcome.AUTHORIZED
    assert service.has_pending(2) is True
    assert service.state_of(2, b.login_id) is AuthState.AWAITING_CODE

    result_b = await service.submit_code(2, b.login_id, "22222")
    assert result_b.outcome is AuthOutcome.AUTHORIZED
    assert result_a.account["tg_user_id"] != result_b.account["tg_user_id"]

    assert [entry["owner_id"] for entry in history.entries] == [1, 2]


@pytest.mark.asyncio
async def test_same_owner_new_login_supersedes_old_one():
    scenario = AuthScenario()
    history = RecordingHistory()
    service, gateways = make_service(scenario, history=history)

    first = await service.begin(1, "+919876543210")
    second = await service.begin(1, "+919876543210")
    assert first.login_id != second.login_id
    assert gateways[0].disconnected is True
    assert service.has_pending(1) is True

    stale = await service.submit_code(1, first.login_id, "00123")
    assert stale.outcome is AuthOutcome.NO_PENDING
    assert any(
        entry["status"] == LoginStatus.CANCELLED.value
        and entry["error_code"] == "SUPERSEDED"
        for entry in history.entries
    )

    fresh = await service.submit_code(1, second.login_id, "00123")
    assert fresh.outcome is AuthOutcome.AUTHORIZED


@pytest.mark.asyncio
async def test_duplicate_account_is_reported():
    scenario = AuthScenario()
    history = RecordingHistory()
    registrar = RecordingRegistrar(duplicate=True)
    service, _ = make_service(scenario, registrar=registrar, history=history)

    sent = await service.begin(1, "+919876543210")
    result = await service.submit_code(1, sent.login_id, "00123")
    assert result.outcome is AuthOutcome.DUPLICATE
    assert result.terminal is True
    assert service.has_pending(1) is False
    assert history.entries[-1]["status"] == LoginStatus.DUPLICATE.value


@pytest.mark.asyncio
async def test_flood_wait_on_send_code():
    scenario = AuthScenario(send_error=FloodWaitError(request=None, capture=42))
    history = RecordingHistory()
    service, _ = make_service(scenario, history=history)

    result = await service.begin(1, "+919876543210")
    assert result.outcome is AuthOutcome.FLOOD_WAIT
    assert result.retry_after == 42
    assert service.has_pending(1) is False
    assert history.entries[-1]["status"] == LoginStatus.FAILED.value
    assert history.entries[-1]["error_code"] == "FLOOD_WAIT"


@pytest.mark.asyncio
async def test_banned_phone_is_terminal():
    scenario = AuthScenario(send_error=PhoneNumberBannedError(request=None))
    service, _ = make_service(scenario)

    result = await service.begin(1, "+919876543210")
    assert result.outcome is AuthOutcome.BANNED
    assert service.has_pending(1) is False


@pytest.mark.asyncio
async def test_invalid_phone_does_not_create_gateway():
    scenario = AuthScenario()
    service, gateways = make_service(scenario)

    result = await service.begin(1, "not-a-phone")
    assert result.outcome is AuthOutcome.INVALID_PHONE
    assert gateways == []


@pytest.mark.asyncio
async def test_code_length_validation_happens_before_telegram():
    scenario = AuthScenario(code_length=5)
    service, gateways = make_service(scenario)

    sent = await service.begin(1, "+919876543210")
    result = await service.submit_code(1, sent.login_id, "123")
    assert result.outcome is AuthOutcome.INVALID_CODE
    assert gateways[0].code_attempts == []
    assert result.attempts_left == 2


@pytest.mark.asyncio
async def test_too_many_code_attempts():
    scenario = AuthScenario()
    service, _ = make_service(scenario, max_code=3)

    sent = await service.begin(1, "+919876543210")
    for _ in range(2):
        result = await service.submit_code(1, sent.login_id, "99999")
        assert result.outcome is AuthOutcome.INVALID_CODE
    final = await service.submit_code(1, sent.login_id, "99999")
    assert final.outcome is AuthOutcome.TOO_MANY_ATTEMPTS
    assert service.has_pending(1) is False


@pytest.mark.asyncio
async def test_too_many_password_attempts():
    scenario = AuthScenario(require_2fa=True)
    service, _ = make_service(scenario, max_password=2)

    sent = await service.begin(1, "+919876543210")
    await service.submit_code(1, sent.login_id, "00123")
    first = await service.submit_password(1, sent.login_id, "nope")
    assert first.outcome is AuthOutcome.INVALID_PASSWORD
    second = await service.submit_password(1, sent.login_id, "nope")
    assert second.outcome is AuthOutcome.TOO_MANY_ATTEMPTS
    assert service.has_pending(1) is False


@pytest.mark.asyncio
async def test_busy_flag_prevents_parallel_submission():
    scenario = AuthScenario()
    service, gateways = make_service(scenario)

    sent = await service.begin(1, "+919876543210")
    pending = service.active(1, sent.login_id)
    assert pending is not None
    pending.busy = True

    result = await service.submit_code(1, sent.login_id, "00123")
    assert result.outcome is AuthOutcome.ERROR
    assert gateways[0].code_attempts == []
    pending.busy = False


@pytest.mark.asyncio
async def test_resend_code_and_resend_limit():
    scenario = AuthScenario()
    service, gateways = make_service(scenario, max_resends=1)

    sent = await service.begin(1, "+919876543210")
    first = await service.resend_code(1, sent.login_id)
    assert first.outcome is AuthOutcome.CODE_SENT
    second = await service.resend_code(1, sent.login_id)
    assert second.outcome is AuthOutcome.TOO_MANY_ATTEMPTS
    assert len(gateways[0].sent_codes) == 2


@pytest.mark.asyncio
async def test_cleanup_expired_disconnects_gateway():
    scenario = AuthScenario()
    now = [1000.0]
    service, gateways = make_service(
        scenario, ttl_seconds=10.0, clock=lambda: now[0]
    )

    sent = await service.begin(1, "+919876543210")
    now[0] += 11
    expired = await service.cleanup_expired()
    assert len(expired) == 1
    assert expired[0].login_id == sent.login_id
    assert service.has_pending(1) is False
    assert gateways[0].disconnected is True

    result = await service.submit_code(1, sent.login_id, "00123")
    assert result.outcome is AuthOutcome.NO_PENDING


@pytest.mark.asyncio
async def test_password_submitted_before_otp_is_rejected():
    scenario = AuthScenario()
    service, _ = make_service(scenario)

    sent = await service.begin(1, "+919876543210")
    result = await service.submit_password(1, sent.login_id, "secret")
    assert result.outcome is AuthOutcome.ERROR
    assert service.has_pending(1) is True


@pytest.mark.asyncio
async def test_invalid_telegram_phone_from_api():
    scenario = AuthScenario(send_error=PhoneNumberInvalidError(request=None))
    service, _ = make_service(scenario)

    result = await service.begin(1, "+919876543210")
    assert result.outcome is AuthOutcome.INVALID_PHONE
    assert service.has_pending(1) is False
