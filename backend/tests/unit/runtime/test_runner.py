"""گذارهای یک اجرای کار: هر شکست یک نتیجهٔ ثبت‌شده است و هیچ نتیجه‌ای دو بار ثبت نمی‌شود (INV-JOB-03، INV-JOB-04)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast, override
from uuid import uuid4

import psycopg
import pytest
from pydantic import Field
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs
from tests.support.clock import FrozenClock
from tests.support.runtime import Note, spec
from tests.support.runtime_fakes import TENANT, FakeJobStore, FakeTenants, FakeUows, claimed

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.context import TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.jobs import JobContext, JobFailed, JobRegistry, JobSpec, QueueName, Retryable
from hesabketab.kernel.jobs import runner as runner_module
from hesabketab.kernel.jobs.backoff import retry_delay
from hesabketab.kernel.jobs.registry import UnknownJobKindError
from hesabketab.kernel.jobs.runner import JobRunner, Outcome
from hesabketab.kernel.jobs.store import ClaimedJob
from hesabketab.kernel.observability.logging import configure_logging

NOW = datetime(2026, 12, 23, 9, tzinfo=UTC)


class Bench:
    def __init__(self, handler: Any, *, tenants: FakeTenants | None = None, **options: Any) -> None:
        self.store, self.uows, self.tenants = FakeJobStore(), FakeUows(), tenants or FakeTenants()
        self.reported: list[Outcome | None] = []
        self.runner = JobRunner(
            JobRegistry([spec(handler, **options)]),
            self.store,
            self.tenants,
            worker_id="w",
            cell_id="local",
            uow=self.uows,
            report=self._report,
            clock=FrozenClock(NOW),
        )

    async def _report(self, job: ClaimedJob, outcome: Outcome | None) -> None:
        self.reported.append(outcome)
        raise ConnectionError("no listener")  # شکست خبر نتیجه را عوض نمی‌کند


def failing(exc: BaseException) -> Any:
    async def handler(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        raise exc

    return handler


async def ok(uow: UnitOfWork, payload: Note, job: JobContext) -> dict[str, str]:
    return {"text": payload.text}


@pytest.mark.inv("INV-JOB-02")
async def test_the_result_is_committed_with_the_effect() -> None:
    seen: list[JobContext] = []

    async def handler(uow: UnitOfWork, payload: Note, job: JobContext) -> dict[str, str]:
        seen.append(job)
        assert uow.ctx.principal.kind == "system"
        return {"text": payload.text}

    b, job = Bench(handler, statement_timeout=timedelta(minutes=2)), claimed(dedupe_key="d")
    job = replace(job, payload={"text": "سلام", "scheduled_for": "2026-12-23T03:30:00+00:00"})
    assert await b.runner.run(job) is Outcome.SUCCEEDED
    [tx] = b.uows.opened
    assert (tx.mode, tx.committed, tx.timeout) == (TxMode.WRITE, True, timedelta(minutes=2))
    assert tx.scope == WriteScope.job(job.id, job.lock_token)
    assert (tx.ctx.request_id, tx.ctx.tenant) == ("req-1", TENANT)
    assert b.store.results == [{"text": "سلام"}]
    [facts] = seen
    assert facts[:6] == (job.id, TENANT.tenant_id, 1, 3, "d", datetime(2026, 12, 23, 3, 30, tzinfo=UTC))
    assert b.reported == [None, Outcome.SUCCEEDED]  # آغاز و پایان


@pytest.mark.parametrize(
    ("exc", "outcome", "code"),
    [
        (JobFailed("core.export.too_large", {"limit": "5"}), Outcome.FAILED, "core.export.too_large"),
        (Retryable("moadian.busy"), Outcome.RETRY, "moadian.busy"),
        (ProblemError(ErrorCode.CONCURRENCY_STALE), Outcome.RETRY, "core.concurrency.stale"),
        (ValueError("شمارهٔ ملی ۰۰۱۲۳۴۵۶۷۸"), Outcome.RETRY, "core.internal.unexpected"),
    ],
)
async def test_a_failure_becomes_a_recorded_transition(exc: Exception, outcome: Outcome, code: str) -> None:
    b = Bench(failing(exc), backoff_base_s=10, backoff_cap_s=600)
    assert await b.runner.run(claimed()) is outcome
    first, second = b.uows.opened
    assert (first.committed, second.committed) == (False, True)  # اثر handler برگشت و گذار جدا ثبت شد
    [settled] = b.store.settled
    assert settled.error["code"] == code
    assert (settled.error["worker"], settled.error["attempt"]) == ("w", 1)
    assert "۰۰۱۲۳۴۵۶۷۸" not in json.dumps(settled.error, ensure_ascii=False)  # متن استثنا ذخیره نمی‌شود
    assert settled.refund is False
    if outcome is Outcome.FAILED:
        assert (settled.status, settled.error["params"], settled.delay) == ("failed", {"limit": "5"}, timedelta(0))
    else:
        assert settled.status == "queued"
        assert timedelta(seconds=8) <= settled.delay <= timedelta(seconds=12)


@pytest.mark.inv("INV-JOB-04")
async def test_the_last_attempt_ends_in_dead() -> None:
    b = Bench(failing(Retryable("moadian.busy", after=timedelta(hours=1))))
    assert await b.runner.run(claimed(attempts=2)) is Outcome.RETRY
    assert b.store.settled[-1].delay == timedelta(hours=1)
    assert await b.runner.run(claimed(attempts=3)) is Outcome.DEAD
    assert b.store.settled[-1].status == "dead"


async def test_a_job_that_waits_for_something_else_never_runs_out_of_attempts() -> None:
    waiting = Retryable("core.export.wrong_state", after=timedelta(minutes=1), counted=False)
    b = Bench(failing(waiting))
    for attempt in (1, 3):  # سقف این کار ۳ است
        assert await b.runner.run(claimed(attempts=attempt)) is Outcome.PAUSED
        settled = b.store.settled[-1]
        assert (settled.status, settled.refund, settled.delay) == ("queued", True, timedelta(minutes=1))
        assert settled.error["code"] == "core.export.wrong_state"


async def test_jobs_this_version_does_not_understand_wait_for_a_newer_one() -> None:
    b = Bench(ok)
    assert await b.runner.run(claimed("core.test.newer")) is Outcome.RETRY
    assert await b.runner.run(claimed(payload={"text": "x", "new_field": 1})) is Outcome.RETRY
    assert await b.runner.run(claimed(payload={"scheduled_for": "tomorrow"})) is Outcome.RETRY
    codes = [s.error["code"] for s in b.store.settled]
    assert codes == ["core.job.kind_unknown", "core.job.payload_invalid", "core.job.payload_invalid"]


@pytest.mark.inv("INV-JOB-03")
async def test_a_lost_lease_writes_and_reports_nothing() -> None:
    called: list[int] = []

    async def handler(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        called.append(1)

    b = Bench(handler)
    b.store.owned = False
    assert await b.runner.run(claimed()) is Outcome.LOST
    assert (called, b.uows.opened[0].committed, b.reported) == ([], False, [None])
    b.store.owned, b.store.completes = True, False  # توکن وسط کار عوض شد
    assert await b.runner.run(claimed()) is Outcome.LOST
    assert (called, b.uows.opened[-1].committed, b.store.settled) == ([1], False, [])
    b = Bench(failing(ProblemError(ErrorCode.JOB_LEASE_LOST)))  # حصار پایگاه داده همین را گفت
    assert await b.runner.run(claimed()) is Outcome.LOST
    assert b.store.settled == []
    b = Bench(failing(ValueError()))
    b.store.owned = True
    settle = b.store.settle

    async def lose(*args: Any, **kwargs: Any) -> bool:
        await settle(*args, **kwargs)
        return False

    b.store.settle = lose  # type: ignore[method-assign]
    assert await b.runner.run(claimed()) is Outcome.LOST


@pytest.mark.inv("INV-JOB-08")
async def test_a_job_of_an_inactive_tenant_waits_without_an_attempt() -> None:
    b = Bench(ok, tenants=FakeTenants(replace(TENANT, status=TenantStatus.SUSPENDED)))
    b.store.allowed = False
    assert await b.runner.run(claimed()) is Outcome.PAUSED
    [settled] = b.store.settled
    assert (settled.status, settled.refund, settled.error["code"]) == ("queued", True, "tenant_suspended")
    # وضعیت وسط اجرا عوض شد و حصار پایگاه داده نوشتن را رد کرد
    b = Bench(failing(ProblemError(ErrorCode.TENANT_READ_ONLY)))
    assert await b.runner.run(claimed()) is Outcome.PAUSED
    assert b.store.settled[-1].refund is True


async def test_an_archived_or_missing_tenant_is_left_to_the_reaper() -> None:
    b = Bench(ok, tenants=FakeTenants(replace(TENANT, status=TenantStatus.ARCHIVED)))
    b.store.allowed = False
    assert await b.runner.run(claimed()) is Outcome.LOST
    b = Bench(ok, tenants=FakeTenants(None))
    assert await b.runner.run(claimed()) is Outcome.LOST
    assert (b.store.settled, b.uows.opened) == ([], [])


async def test_a_job_that_says_pause_never_runs_in_an_inactive_tenant() -> None:
    """فهرست پایگاه داده اجازه می‌دهد ولی شناسنامهٔ کار نه: ناهماهنگی دیده می‌شود، نه نوشتن پنهان."""
    b = Bench(ok, tenants=FakeTenants(replace(TENANT, status=TenantStatus.READ_ONLY)))
    with capture_logs() as logs:
        assert await b.runner.run(claimed()) is Outcome.RETRY
    assert "job_attempt_failed" in {entry["event"] for entry in logs}
    assert b.store.results == []


async def test_a_read_class_job_reads_in_one_transaction_and_ends_in_another() -> None:
    b = Bench(ok, tenants=FakeTenants(replace(TENANT, status=TenantStatus.READ_ONLY)), read_only_tenant="read")
    assert await b.runner.run(claimed()) is Outcome.SUCCEEDED
    assert [(tx.mode, tx.scope is None) for tx in b.uows.opened] == [(TxMode.READ, True), (TxMode.WRITE, False)]
    assert b.store.results == [{"text": "سلام"}]


async def test_the_backoff_is_that_of_the_spec_not_of_the_row() -> None:
    """`core.schedule_fire` ستون‌های backoff را پر نمی‌کند؛ کار زمان‌بندی‌شده با ۱۵ ثانیه و شش ساعت ساخته می‌شود."""
    b = Bench(failing(Retryable("moadian.busy")), max_attempts=9, backoff_base_s=600, backoff_cap_s=1200)
    row = claimed(attempts=1, backoff_base_s=15, backoff_cap_s=21600)
    assert await b.runner.run(row) is Outcome.RETRY
    assert await b.runner.run(replace(row, attempts=2)) is Outcome.RETRY
    first, second = (s.delay.total_seconds() for s in b.store.settled)
    assert 480 <= first <= 720
    assert 960 <= second <= 1440


async def test_a_cancellation_from_inside_is_a_failed_attempt() -> None:
    """handler یک task کمکی لغوشده را منتظر ماند. این نه خاموشی کارگر است و نه پایان lease؛ تلاش شمرده می‌شود."""

    async def handler(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        helper = asyncio.create_task(asyncio.sleep(60))
        helper.cancel()
        await helper

    b = Bench(handler)
    assert await b.runner.run(claimed(attempts=2)) is Outcome.RETRY
    assert await b.runner.run(claimed(attempts=3)) is Outcome.DEAD
    assert [(s.refund, s.error["error"]) for s in b.store.settled] == [(False, "CancelledError")] * 2


async def test_a_cancellation_from_outside_settles_nothing() -> None:
    entered = asyncio.Event()

    async def handler(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        entered.set()
        await asyncio.Event().wait()

    b = Bench(handler)
    task = asyncio.create_task(b.runner.run(claimed()))
    await asyncio.wait_for(entered.wait(), 10)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert b.store.settled == []


async def test_a_slow_listener_holds_nothing_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner_module, "_REPORT_S", 0.02)
    b = Bench(ok)

    async def never(job: ClaimedJob, outcome: Outcome | None) -> None:
        await asyncio.Event().wait()

    b.runner = JobRunner(
        JobRegistry([spec(ok)]), b.store, b.tenants, worker_id="w", cell_id="local", uow=b.uows, report=never
    )
    # شنونده هرگز تمام نمی‌شود، پس هر مهلتی که سرعت ماشین را نسنجد همان را ثابت می‌کند
    async with asyncio.timeout(60):
        assert await b.runner.run(claimed()) is Outcome.SUCCEEDED


class Address(Dto):
    city: str
    lines: dict[str, int]


BAD_ADDRESS = {"city": 482913, "lines": {"کوچهٔ لاله": "علی رضایی"}}
SECRETS = ("علی رضایی", "کوچهٔ لاله", "Xk7-pq9", "482913")


@pytest.mark.inv("INV-SEC-02")
@pytest.mark.parametrize("where", ["payload", "handler", "cause", "group"])
async def test_no_value_of_the_payload_reaches_the_log(where: str, capsys: pytest.CaptureFixture[str]) -> None:
    """پیام `pydantic.ValidationError` خود مقدار را دارد و پوشانندهٔ لاگ نام و نشانی را نمی‌شناسد."""
    body = {"text": "کد ورود: 482913", "full_name": "علی رضایی", "secret_word": "Xk7-pq9"}

    async def handler(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        try:
            Address.model_validate(BAD_ADDRESS)
        except ValueError as exc:
            if where == "cause":
                raise RuntimeError("the address is unusable") from exc
            if where == "group":
                raise ExceptionGroup("two", [exc, KeyError("x")]) from None
            raise

    b = Bench(handler)
    configure_logging("INFO", "json")
    assert await b.runner.run(claimed(payload=body if where == "payload" else {"text": "x"})) is Outcome.RETRY
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    [failed] = [line for line in lines if line["event"] == "job_attempt_failed"]
    assert [s for s in SECRETS if s in json.dumps(lines, ensure_ascii=False)] == []
    # محل و نوع هر خطا برای رفع اشکال می‌ماند
    expected = ("full_name: extra_forbidden",) if where == "payload" else ("city: string_type", "lines.*: int_parsing")
    assert all(part in failed["exception"] for part in expected)
    assert "Traceback" in failed["exception"]


async def test_database_trouble_while_settling_is_not_hidden() -> None:
    b = Bench(failing(ValueError()))
    b.store.trouble = [OperationalError("x", {}, Exception())]
    with pytest.raises(OperationalError):
        await b.runner.run(claimed())
    assert Outcome.RETRY not in b.reported


async def test_release_returns_the_job_untouched() -> None:
    b = Bench(ok)
    assert await b.runner.release(claimed()) is Outcome.PAUSED
    [settled] = b.store.settled
    assert (settled.status, settled.refund, settled.error["code"]) == ("queued", True, "core.job.interrupted")


# ---------------------------------------------------------------- کار دومرحله‌ای


class Call:
    def __init__(self, uows: list[FakeUows], *, prepared: str | None = "درخواست") -> None:
        self.steps: list[tuple[str, int]] = []
        self._uows = uows
        self._prepared = prepared

    def _note(self, step: str) -> None:
        self.steps.append((step, self._uows[0].open))

    async def prepare(self, uow: UnitOfWork, payload: Note, job: JobContext) -> str | None:
        self._note("prepare")
        return self._prepared

    async def call(self, prepared: str, job: JobContext) -> str:
        self._note("call")
        return f"{prepared}: ok"

    async def finish(
        self, uow: UnitOfWork, payload: Note, prepared: str, result: str, job: JobContext
    ) -> dict[str, str]:
        self._note("finish")
        return {"answer": result}


@pytest.mark.parametrize("status", [TenantStatus.ACTIVE, TenantStatus.READ_ONLY])
async def test_no_transaction_waits_for_the_network(status: TenantStatus) -> None:
    uows: list[FakeUows] = []
    call = Call(uows)
    b = Bench(call, tenants=FakeTenants(replace(TENANT, status=status)), read_only_tenant="read")
    uows.append(b.uows)
    assert await b.runner.run(claimed()) is Outcome.SUCCEEDED
    assert call.steps == [("prepare", 1), ("call", 0), ("finish", 1)]
    assert b.store.results == [{"answer": "درخواست: ok"}]


@pytest.mark.parametrize("status", [TenantStatus.ACTIVE, TenantStatus.READ_ONLY])
async def test_prepare_may_say_there_is_nothing_left_to_do(status: TenantStatus) -> None:
    uows: list[FakeUows] = []
    call = Call(uows, prepared=None)
    b = Bench(call, tenants=FakeTenants(replace(TENANT, status=status)), read_only_tenant="read")
    uows.append(b.uows)
    assert await b.runner.run(claimed()) is Outcome.SUCCEEDED
    assert (call.steps, b.store.results) == ([("prepare", 1)], [None])


class Long(Call):
    """کاری که در مرحلهٔ بی‌تراکنش پیشرفت خود را می‌گوید."""

    def __init__(self, uows: list[FakeUows], before: Callable[[], None] = lambda: None) -> None:
        super().__init__(uows)
        self._before = before

    @override
    async def call(self, prepared: str, job: JobContext) -> str:
        self._before()
        for done in range(501):
            await job.report(done, 500)
        return await super().call(prepared, job)


async def test_progress_is_told_at_most_once_a_second_and_always_at_the_end() -> None:
    uows: list[FakeUows] = []
    b, job = Bench(Long(uows)), claimed()
    uows.append(b.uows)
    assert await b.runner.run(job) is Outcome.SUCCEEDED
    assert (b.store.progressed[0], b.store.progressed[-1]) == ((0, 500), (500, 500))
    assert len(b.store.progressed) < 20
    told = b.uows.opened[1:-1]  # میان prepare و finish، هر خبر در تراکنش کوتاه خودش
    assert len(told) == len(b.store.progressed)
    assert all(tx.committed and tx.scope == WriteScope.job(job.id, job.lock_token) for tx in told)
    assert b.reported == [None, *[None] * len(told), Outcome.SUCCEEDED]


async def test_a_worker_that_lost_the_job_stops_at_the_next_report() -> None:
    uows: list[FakeUows] = []
    work = Long(uows, lambda: setattr(b.store, "owned", False))
    b = Bench(work)
    uows.append(b.uows)
    assert await b.runner.run(claimed()) is Outcome.LOST
    assert [step for step, _ in work.steps] == ["prepare"]
    assert (b.store.progressed, b.store.results, b.store.settled) == ([(0, 500)], [], [])


async def test_progress_that_cannot_be_written_does_not_spoil_the_work() -> None:
    uows: list[FakeUows] = []
    refused = ProblemError(ErrorCode.TENANT_READ_ONLY)
    b = Bench(Long(uows, lambda: b.store.trouble.append(refused)))
    uows.append(b.uows)
    assert await b.runner.run(claimed()) is Outcome.SUCCEEDED
    assert b.store.progressed == [(500, 500)]


def conflict_once(step: Callable[..., Awaitable[Any]]) -> Any:
    """نخستین تراکنش همین مرحله قربانی بن‌بست می‌شود."""
    left = [OperationalError("UPDATE", {}, psycopg.errors.DeadlockDetected())]

    async def run(*args: Any, **options: Any) -> Any:
        result = await step(*args, **options)
        if left:
            raise left.pop()
        return result

    return run


@pytest.mark.parametrize("status", [TenantStatus.ACTIVE, TenantStatus.READ_ONLY])
@pytest.mark.parametrize("phase", ["prepare", "finish"])
async def test_a_deadlock_repeats_the_transaction_not_the_call(phase: str, status: TenantStatus) -> None:
    """بن‌بست `finish` پس از پذیرفته شدن درخواست بیرونی، درخواست را از نو نمی‌فرستد و تلاش هم نمی‌سوزاند."""
    uows: list[FakeUows] = []
    call = Call(uows)
    setattr(call, phase, conflict_once(getattr(call, phase)))
    b = Bench(call, tenants=FakeTenants(replace(TENANT, status=status)), read_only_tenant="read")
    uows.append(b.uows)
    assert await b.runner.run(claimed()) is Outcome.SUCCEEDED
    steps = [step for step, _ in call.steps]
    assert (steps.count(phase), steps.count("call")) == (2, 1)
    assert b.store.settled == []


async def test_a_deadlock_repeats_a_reading_job_and_a_settlement() -> None:
    b = Bench(conflict_once(ok), tenants=FakeTenants(replace(TENANT, status=TenantStatus.READ_ONLY)),
              read_only_tenant="read")  # fmt: skip
    assert await b.runner.run(claimed()) is Outcome.SUCCEEDED
    b = Bench(failing(JobFailed("core.export.too_large")))
    b.store.settle = conflict_once(b.store.settle)  # type: ignore[method-assign]
    assert await b.runner.run(claimed()) is Outcome.FAILED


# ---------------------------------------------------------------- شناسنامه و رجیستری


class Other(Dto):
    x: int


@pytest.mark.parametrize(
    "values",
    [
        {"kind": "Bad"},
        {"kind": "nomodule"},
        {"max_attempts": 0},
        {"max_attempts": 101},
        {"backoff_base_s": 0},
        {"backoff_base_s": 60, "backoff_cap_s": 30},
        {"backoff_cap_s": 86401},
    ],
)
def test_a_spec_follows_the_checks_of_the_table(values: dict[str, Any]) -> None:
    fields: dict[str, Any] = {"kind": "core.x", "queue": QueueName.DEFAULT, "payload_model": Other, "handler": ok}
    with pytest.raises(ValueError, match=r"kind|max_attempts|backoff"):
        JobSpec(**(fields | values))


class Turned(Dto):
    scheduled_for: str


class Aliased(Dto):
    when: str = Field(alias="scheduled_for")


@pytest.mark.parametrize("model", [Turned, Aliased])
def test_the_name_of_the_turn_is_reserved(model: type[Dto]) -> None:
    """`core.schedule_fire` همین نام را به payload می‌افزاید و runner برمی‌دارد؛ چنین کاری هرگز اجرا نمی‌شد."""
    with pytest.raises(ValueError, match="reserved"):
        JobSpec(kind="core.x", queue=QueueName.DEFAULT, payload_model=model, handler=cast("Any", ok))


def test_the_registry_checks_what_it_is_given() -> None:
    note = spec()
    registry = JobRegistry([note])
    assert (list(registry), note.kind in registry, registry.by_kind()) == ([note], True, {note.kind: note})
    with pytest.raises(UnknownJobKindError, match=r"core\.other"):
        registry.get("core.other")
    with pytest.raises(ValueError, match="twice"):
        JobRegistry([note, spec()])

    class Module:
        job_kinds = {"core.other": "m:x"}  # noqa: RUF012

    for wrong in (note, object()):
        with pytest.raises(TypeError, match="does not point"):
            JobRegistry.from_modules([Module()], lambda _, wrong=wrong: wrong)  # type: ignore[list-item,misc]


def test_backoff_grows_and_stops_at_the_cap() -> None:
    for attempt, seconds in ((1, 15), (2, 30), (5, 240), (11, 15360), (12, 21600), (100, 21600), (0, 15)):
        delays = {retry_delay(attempt, base_s=15, cap_s=21600) for _ in range(50)}
        assert len(delays) > 1
        assert all(0.8 * seconds <= d.total_seconds() <= 1.2 * seconds for d in delays)


def test_a_claimed_job_hides_its_payload() -> None:
    assert "سلام" not in repr(claimed(id=uuid4()))
