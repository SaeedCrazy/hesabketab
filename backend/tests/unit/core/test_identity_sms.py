"""پیامک: فرستندهٔ ساختگی فقط در `dev` و `test`، جایگزین، مهلت و صف محدود."""

from __future__ import annotations

import asyncio
import json
import stat
from collections.abc import Mapping
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from hesabketab.core.infra import identity_sms
from hesabketab.core.infra.identity_sms import SmsOutbox, SmsResult
from hesabketab.integrations.api.sms import DEV_SMS_LOG, FakeSmsSender, SmsConfigurationError, SmsSenders
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.settings import Deployment, ObjectStoreSettings, Settings

REAL: tuple[Deployment, ...] = ("saas", "onprem", "edge")
PHONE, CODE = "09120000000", "482613"


class Provider:
    def __init__(self, *, fails: Exception | None = None, delay: float = 0) -> None:
        self.calls: list[tuple[str, str]] = []
        self._fails, self._delay = fails, delay

    async def send_pattern(self, to: str, pattern: str, params: Mapping[str, str], idem_key: str) -> SmsResult:
        self.calls.append((to, idem_key))
        await asyncio.sleep(self._delay)
        if self._fails is not None:
            raise self._fails
        return SmsResult(provider="test", message_id=idem_key)

    async def send_text(self, to: str, text: str, idem_key: str) -> SmsResult:
        return await self.send_pattern(to, "", {}, idem_key)


@pytest.mark.parametrize("deployment", REAL)
def test_the_fake_sender_never_exists_in_a_real_installation(deployment: Deployment) -> None:
    with pytest.raises(SmsConfigurationError):
        FakeSmsSender(deployment)
    settings = Settings.model_construct(deployment=deployment)
    with pytest.raises(SmsConfigurationError, match=deployment):
        SmsSenders()(settings)


async def test_the_fake_sender_remembers_and_writes_only_in_dev(tmp_path: Path) -> None:
    store = ObjectStoreSettings(fs_root=tmp_path / "data" / "objects")
    (sender,) = SmsSenders()(Settings.model_construct(deployment="dev", object_store=store))
    for _ in range(2):
        await sender.send_pattern(PHONE, "login", {"code": CODE}, "one")
    path = tmp_path / "data" / DEV_SMS_LOG
    assert [json.loads(line)["params"] for line in path.read_text().splitlines()] == [{"code": CODE}]
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    (quiet,) = SmsSenders()(Settings.model_construct(deployment="test", object_store=store))
    await quiet.send_text(PHONE, "سلام", "two")
    assert len(path.read_text().splitlines()) == 1


async def test_a_second_provider_takes_over_and_a_third_does_not() -> None:
    broken, slow, spare = Provider(fails=RuntimeError(PHONE)), Provider(delay=5), Provider()
    with capture_logs() as logs:
        assert await SmsOutbox([broken, spare]).deliver(PHONE, "login", {"code": CODE}, "k")
        assert await SmsOutbox([slow, spare], timeout_s=0.01).deliver(PHONE, "login", {"code": CODE}, "k")
        assert not await SmsOutbox([broken, broken, spare]).deliver(PHONE, "login", {"code": CODE}, "k")
    assert len(spare.calls) == 2
    assert PHONE not in repr(logs)
    assert CODE not in repr(logs)


async def test_a_flood_waits_in_line_and_then_is_dropped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(identity_sms, "_MAX_WAITING", 30)
    running = peak = done = 0

    async def work() -> None:
        nonlocal running, peak, done
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0)
        running -= 1
        done += 1

    outbox = SmsOutbox([])
    with capture_logs() as logs:
        for _ in range(35):
            outbox.spawn(work())
        await outbox.drain()
    assert done == 30
    assert peak <= 20
    assert [entry["event"] for entry in logs].count("sms_queue_full") == 5


async def test_a_failure_after_the_answer_is_only_logged() -> None:
    async def work() -> None:
        raise RuntimeError(PHONE)

    outbox = SmsOutbox([])
    with capture_logs() as logs:
        outbox.spawn(work())
        await outbox.drain()
    assert [(entry["event"], entry["reason"]) for entry in logs] == [("sms_work_failed", "RuntimeError")]


def test_a_process_without_sms_says_so() -> None:
    outbox = SmsOutbox(None)
    assert not outbox.available
    with pytest.raises(ProblemError) as caught:
        outbox.require()
    assert caught.value.code is ErrorCode.INTERNAL_PORT_MISSING
