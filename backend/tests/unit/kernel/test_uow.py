"""UnitOfWork بی پایگاه داده: ترتیب دستورها، بافر savepoint و قواعد استفاده.

رفتار واقعی روی PostgreSQL در `tests/integration/kernel/test_uow.py` است.
"""

from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import replace
from datetime import timedelta
from typing import ClassVar
from uuid import UUID

import psycopg
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from structlog.testing import capture_logs
from tests.support.doubles import TENANT, FakeSession, context, db_error, fake_uow
from tests.support.problems import raises_problem

from hesabketab.contracts.events import DomainEvent
from hesabketab.kernel.context import Impersonation, Isolation, TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db import uow as uow_module
from hesabketab.kernel.db.guc import UnregisteredGucError, configure_gucs
from hesabketab.kernel.db.uow import (
    AuditEntry,
    NestedUnitOfWorkError,
    UnitOfWork,
    configure_db_router,
    current_db_router,
    unit_of_work,
)
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.modules import GucSpec

ID = UUID(int=5)
READ_ONLY = replace(TENANT, status=TenantStatus.READ_ONLY)
SUPPORT = Impersonation(UUID(int=1), UUID(int=2), "platform_support", "read_only")


class Happened(DomainEvent):
    EVENT_TYPE: ClassVar[str] = "core.probe.happened"


class Router:
    cell_id = "local"

    def __init__(self) -> None:
        self.asked: list[tuple[str, TxMode]] = []

    def engine(self, cell_id: str, mode: TxMode) -> str:
        self.asked.append((cell_id, mode))
        return "engine"


class Sessions(list[FakeSession]):
    """نشست‌های ساخته‌شده؛ `next_answers` پاسخ نشست بعدی است."""

    next_answers: dict[str, list[dict[str, object]] | Exception]


@pytest.fixture
def sessions(monkeypatch: pytest.MonkeyPatch) -> Iterator[Sessions]:
    made = Sessions()
    made.next_answers = {}

    def build(engine: object, **options: object) -> FakeSession:
        assert engine == "engine"
        assert options["autoflush"] is False
        made.append(FakeSession(made.next_answers))
        made.next_answers = {}
        return made[-1]

    monkeypatch.setattr(uow_module, "AsyncSession", build)
    previous = configure_db_router(Router())  # type: ignore[arg-type]
    yield made
    configure_db_router(previous)


def record(calls: list[str], name: str) -> Callable[[], Awaitable[None]]:
    async def run() -> None:
        calls.append(name)

    return run


@pytest.mark.inv("INV-ARCH-05")
def test_session_without_ctx_raises() -> None:
    """نشستی که `unit_of_work` نساخته حتی تراکنش هم باز نمی‌کند."""
    engine = create_engine("sqlite://")
    with uow_module._HkSession(engine) as session:
        with pytest.raises(RuntimeError, match="only inside unit_of_work"):
            session.execute(text("SELECT 1"))
        session.info["hk_ctx"] = context()
        assert session.scalar(text("SELECT 1")) == 1
    engine.dispose()


def test_router_must_be_configured() -> None:
    previous = configure_db_router(None)
    try:
        with pytest.raises(RuntimeError, match="configure_db_router"):
            current_db_router()
    finally:
        configure_db_router(previous)


@pytest.mark.parametrize(
    ("scope", "audit_first"),
    [
        (None, False),
        (WriteScope.route("core.export.request"), False),
        (WriteScope.job(ID, ID), True),
        (WriteScope.delivery(ID, "core.webhooks", "w1"), True),
    ],
)
async def test_a_job_or_delivery_completes_after_its_audit(
    sessions: Sessions, scope: WriteScope | None, audit_first: bool
) -> None:
    """حصار نوشتن مستأجر غیرفعال فقط تا وقتی کار running است ممیزی آن را می‌پذیرد."""
    seen: list[bool] = []

    async def complete() -> None:
        seen.append(any("core.audit_log" in s for s in sessions[0].log))

    async with unit_of_work(context(), TxMode.WRITE, write_scope=scope) as uow:
        uow.on_complete(complete)
        uow.record_audit(AuditEntry(action="core.company.create"))
    assert seen == [audit_first]


async def test_statements_and_commit_order(sessions: Sessions) -> None:
    calls: list[str] = []
    async with unit_of_work(context(), TxMode.WRITE, isolation=Isolation.SERIALIZABLE) as uow:
        uow.record_audit(AuditEntry(action="core.company.create"))
        uow.record_audit(AuditEntry(action="core.company.delete", outcome="denied"))
        uow.record_event(Happened(), aggregate_type="core.company", aggregate_id=ID)
        uow.run_after_commit(record(calls, "after"))
        uow.on_complete(record(calls, "completed"))
        assert calls == []
    (session,) = sessions
    assert session.info["hk_ctx"] == uow.ctx
    short = [s.split(" (")[0].split(" set_config")[0].split("(")[0] for s in session.log]
    assert short == [
        "BEGIN",
        "SET TRANSACTION ISOLATION LEVEL SERIALIZABLE",
        "SELECT",
        "WITH written AS",  # رویداد و بیدارباش worker با هم
        "INSERT INTO core.audit_log",
        "COMMIT",
        "CLOSE",
    ]
    assert calls == ["completed", "after"]
    context_values = session.statements[1].params
    assert context_values["tenant_id"] == str(TENANT.tenant_id)
    assert (context_values["statement_timeout"], context_values["lock_timeout"]) == ("15000ms", "5000ms")
    (audit,) = session.find("INSERT INTO core.audit_log")
    assert audit.params["rows"].index("company.create") < audit.params["rows"].index("company.delete")
    (event,) = session.find("INSERT INTO core.outbox_event")
    assert session.find("pg_notify") == [event]
    assert (event.params["channel"], event.params["cell"]) == ("hk_wake", "local")


async def test_nothing_recorded_means_nothing_written(sessions: Sessions) -> None:
    async with unit_of_work(context(), TxMode.READ, statement_timeout=timedelta(seconds=2)) as uow:
        assert not uow.writable
    assert sessions[0].statements[0].sql.endswith("READ COMMITTED READ ONLY")
    assert sessions[0].statements[1].params["statement_timeout"] == "2000ms"
    assert len(sessions[0].statements) == 2


@pytest.mark.parametrize(
    ("limit", "sent"),
    [
        (timedelta(microseconds=1), "1ms"),
        (timedelta(microseconds=1500), "2ms"),
        (timedelta(milliseconds=4321), "4321ms"),
        (None, "15000ms"),
    ],
)
async def test_a_timeout_never_becomes_no_limit(sessions: Sessions, limit: timedelta | None, sent: str) -> None:
    """`statement_timeout = 0` در PostgreSQL یعنی بی سقف."""
    async with unit_of_work(context(), TxMode.READ, statement_timeout=limit):
        pass
    assert sessions[0].statements[1].params["statement_timeout"] == sent


@pytest.mark.parametrize("limit", [timedelta(0), timedelta(seconds=-1)])
async def test_a_timeout_must_be_positive(sessions: Sessions, limit: timedelta) -> None:
    with pytest.raises(ValueError, match="must be positive"):
        async with unit_of_work(context(), TxMode.READ, statement_timeout=limit):
            pytest.fail("not reached")


async def test_a_swallowed_database_error_is_refused(sessions: Sessions) -> None:
    """بیرون savepoint، درون آن و در قلاب تکمیل؛ هیچ‌کدام COMMIT و کار پس از commit ندارد."""
    calls: list[str] = []

    async def swallow() -> None:
        sessions[-1].answers["SELECT broken"] = db_error("23505", "duplicate")
        with contextlib.suppress(psycopg.Error):
            await sessions[-1].execute(text("SELECT broken"))

    async def in_body(uow: UnitOfWork) -> None:
        uow.run_after_commit(record(calls, "after"))
        await swallow()

    async def in_savepoint(uow: UnitOfWork) -> None:
        uow.run_after_commit(record(calls, "after"))
        async with uow.savepoint():
            await swallow()

    async def in_completion(uow: UnitOfWork) -> None:
        uow.run_after_commit(record(calls, "after"))
        uow.on_complete(swallow)

    for body in (in_body, in_savepoint, in_completion):
        with pytest.raises(RuntimeError, match=r"swallowed outside uow\.savepoint"):
            async with unit_of_work(context(), TxMode.WRITE) as uow:
                await body(uow)
        assert sessions[-1].log[-2:] == ["ROLLBACK", "CLOSE"], body.__name__
    assert calls == []


async def test_request_wake_notifies_without_an_event(sessions: Sessions) -> None:
    async with unit_of_work(context(), TxMode.WRITE) as uow, uow.savepoint():
        uow.request_wake()
    assert len(sessions[0].find("pg_notify")) == 1


async def test_delivery_scope_is_the_causation_of_its_events(sessions: Sessions) -> None:
    scope = WriteScope.delivery(ID, "tax.moadian", "w1")
    async with unit_of_work(context(tenant=READ_ONLY), TxMode.WRITE, write_scope=scope) as uow:
        assert uow.writable
        uow.record_event(Happened(), aggregate_type="core.company", aggregate_id=ID)
    assert sessions[0].statements[1].params["write_scope"] == f"delivery:{ID}:tax.moadian"
    assert sessions[0].statements[1].params["worker_id"] == "w1"
    (event,) = sessions[0].find("INSERT INTO core.outbox_event")
    assert event.params["headers"] == f'{{"causation_id":"{ID}","correlation_id":"req-0001"}}'


@pytest.mark.parametrize(
    ("tenant", "support", "scope", "writable"),
    [
        (TENANT, None, None, True),
        (READ_ONLY, None, None, False),
        (READ_ONLY, None, WriteScope.route("core.support_grant"), True),
        (replace(TENANT, status=TenantStatus.EXPORTING), None, WriteScope.route("core.support_grant"), False),
        (replace(TENANT, status=TenantStatus.ARCHIVED), None, WriteScope.job(ID, ID), False),
        (TENANT, SUPPORT, None, False),
        (TENANT, replace(SUPPORT, mode="read_write"), None, True),
        (None, None, None, True),
    ],
)
async def test_which_transactions_are_read_only(
    sessions: Sessions, tenant: object, support: object, scope: WriteScope | None, writable: bool
) -> None:
    sessions.next_answers = {"impersonation_check": [{"mode": "read_write"}]}
    ctx = context(tenant=tenant, impersonation=support)
    async with unit_of_work(ctx, TxMode.WRITE, write_scope=scope) as uow:
        assert uow.writable is writable
    assert sessions[0].statements[0].sql.endswith(" READ ONLY") is not writable
    assert len(sessions[0].find("impersonation_check")) == (support is not None)


async def test_a_read_only_grant_cannot_open_a_write_transaction(sessions: Sessions) -> None:
    sessions.next_answers = {"impersonation_check": [{"mode": "read_only"}]}
    ctx = context(impersonation=replace(SUPPORT, mode="read_write"))
    with raises_problem(ErrorCode.AUTH_FORBIDDEN):
        async with unit_of_work(ctx, TxMode.WRITE):
            pytest.fail("not reached")
    assert sessions[0].log[-2:] == ["ROLLBACK", "CLOSE"]


async def test_database_errors_become_problems(sessions: Sessions) -> None:
    sessions.next_answers = {"SELECT broken": db_error("23505", "duplicate", constraint="x")}
    with raises_problem(ErrorCode.CONFLICT_DUPLICATE):
        async with unit_of_work(context(), TxMode.WRITE) as uow:
            await uow.session.execute(text("SELECT broken"))
    sessions.next_answers = {"SELECT set_config": PoolTimeoutError("pool")}
    with raises_problem(ErrorCode.DB_BUSY):
        async with unit_of_work(context(), TxMode.READ):
            pytest.fail("not reached")


async def test_an_error_raised_by_commit_is_mapped(sessions: Sessions) -> None:
    def deferred_trigger() -> None:
        raise DBAPIError("COMMIT", None, db_error("P0001", "HK_IDEMPOTENCY_INCOMPLETE: key"))

    calls: list[str] = []
    with raises_problem(ErrorCode.INTERNAL_INVARIANT):
        async with unit_of_work(context(), TxMode.WRITE) as uow:
            sessions[0].on_commit = deferred_trigger
            uow.run_after_commit(record(calls, "after"))
    assert calls == []


async def test_savepoint_buffers(sessions: Sessions) -> None:
    calls: list[str] = []
    async with unit_of_work(context(), TxMode.WRITE) as uow:
        uow.record_audit(AuditEntry(action="core.probe.first"))
        with raises_problem(ErrorCode.RESOURCE_NOT_FOUND):
            async with uow.savepoint():
                uow.record_audit(AuditEntry(action="core.probe.dropped"))
                uow.record_event(Happened(), aggregate_type="x", aggregate_id=ID)
                uow.run_after_commit(record(calls, "dropped"))
                raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        sessions[0].answers["SELECT broken"] = db_error("40001")
        with raises_problem(ErrorCode.CONCURRENCY_CONFLICT):
            async with uow.savepoint():
                await uow.session.execute(text("SELECT broken"))
        async with uow.savepoint():
            uow.record_audit(AuditEntry(action="core.probe.kept"))
            uow.run_after_commit(record(calls, "kept"))
    (audit,) = sessions[0].find("INSERT INTO core.audit_log")
    assert "core.probe.first" in audit.params["rows"]
    assert "core.probe.kept" in audit.params["rows"]
    assert "core.probe.dropped" not in audit.params["rows"]
    assert sessions[0].find("INSERT INTO core.outbox_event") == []
    assert calls == ["kept"]


async def test_savepoints_close_in_order() -> None:
    uow = fake_uow()
    outer, inner = uow.savepoint(), uow.savepoint()
    await outer.__aenter__()
    await inner.__aenter__()
    with pytest.raises(RuntimeError, match="reverse order"):
        await outer.__aexit__(None, None, None)


async def test_nested_unit_of_work_raises_and_leaves_the_outer_one_open(sessions: Sessions) -> None:
    async with unit_of_work(context(), TxMode.WRITE):
        with pytest.raises(NestedUnitOfWorkError):
            async with unit_of_work(context(), TxMode.READ):
                pytest.fail("not reached")
    assert sessions[0].log[-2:] == ["COMMIT", "CLOSE"]
    async with unit_of_work(context(), TxMode.READ):  # پس از پایان آزاد است
        pass


async def test_recording_needs_a_write_transaction_and_a_tenant() -> None:
    reading, nobody = fake_uow(mode=TxMode.READ, writable=False), fake_uow(context(tenant=None))
    for uow, message in ((reading, "needs a WRITE"), (nobody, "needs a tenant")):
        with pytest.raises(RuntimeError, match=message):
            uow.record_event(Happened(), aggregate_type="x", aggregate_id=ID)
        with pytest.raises(RuntimeError, match=message):
            uow.record_audit(AuditEntry(action="core.probe.read"))
        with pytest.raises(RuntimeError, match=message):
            uow.request_wake()
    assert reading.tenant_id == TENANT.tenant_id
    with pytest.raises(RuntimeError, match="has no tenant"):
        _ = nobody.tenant_id


async def test_denied_audit_gets_its_own_transaction(sessions: Sessions) -> None:
    denied = AuditEntry(action="core.member.read", outcome="denied")
    with raises_problem(ErrorCode.AUTH_FORBIDDEN):
        async with unit_of_work(context(impersonation=None), TxMode.WRITE) as uow:
            uow.record_audit(denied)
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
    assert [s.log[-2] for s in sessions] == ["ROLLBACK", "COMMIT"]
    assert sessions[0].find("INSERT INTO core.audit_log") == []
    assert len(sessions[1].find("INSERT INTO core.audit_log")) == 1
    async with unit_of_work(context(), TxMode.READ) as uow:
        uow.record_audit(denied)
    assert len(sessions[3].find("INSERT INTO core.audit_log")) == 1


async def test_a_failing_apart_audit_keeps_the_first_error(sessions: Sessions) -> None:
    with capture_logs() as logs, raises_problem(ErrorCode.RESOURCE_NOT_FOUND):
        async with unit_of_work(context(), TxMode.WRITE) as uow:
            uow.record_audit(AuditEntry(action="core.member.read", outcome="failed"))
            sessions.next_answers = {
                "INSERT INTO core.audit_log": db_error("25006", "HK_TENANT_READ_ONLY: tenant is x")
            }
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    assert logs[-1]["event"] == "audit_apart_failed"
    assert logs[-1]["actions"] == ["core.member.read"]


async def test_failing_callback_is_logged_only(sessions: Sessions) -> None:
    async def broken() -> None:
        raise OSError("cache")

    calls: list[str] = []
    with capture_logs() as logs:
        async with unit_of_work(context(), TxMode.WRITE) as uow:
            uow.run_after_commit(broken)
            uow.run_after_commit(record(calls, "second"))
    assert calls == ["second"]
    assert [e["event"] for e in logs] == ["after_commit_failed"]


async def test_module_guc_goes_through_the_registry() -> None:
    session = FakeSession()
    uow = fake_uow(session=session)
    configure_gucs([GucSpec("hk.probe_flag", "on|off")])
    try:
        await uow.set_registered_guc("hk.probe_flag", "on")
        with pytest.raises(UnregisteredGucError):
            await uow.set_registered_guc("hk.probe_flag", "x")
    finally:
        configure_gucs([])
    assert [s.params for s in session.statements] == [{"name": "hk.probe_flag", "value": "on"}]


def test_completion_step_is_single() -> None:
    uow = fake_uow()
    uow.on_complete(record([], "a"))
    with pytest.raises(RuntimeError, match="already has a completion"):
        uow.on_complete(record([], "b"))


def test_unit_of_work_needs_a_task(sessions: Sessions) -> None:
    generator = unit_of_work(context(), TxMode.READ).__aenter__()
    with pytest.raises(RuntimeError, match=r"event loop|asyncio task"):
        generator.__await__().send(None)
