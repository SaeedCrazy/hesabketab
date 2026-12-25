"""UnitOfWork روی PostgreSQL واقعی با نقش `hk_app` (۰۱ §۵-۵؛ INV-TEN-03، INV-ARCH-05، INV-ARCH-06).

ترتیب commit، برگشت، savepoint، لغو درخواست، خطای COMMIT، تکرار برخورد و حصار نوشتن.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
from collections.abc import Callable
from datetime import timedelta
from typing import ClassVar
from uuid import UUID

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs
from tests.support import tenants
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.problems import raises_problem
from tests.support.tenants import SeedTenant, open_support_session

from hesabketab.contracts.events import DomainEvent
from hesabketab.kernel.context import (
    Impersonation,
    Isolation,
    Principal,
    RequestContext,
    TenantStatus,
    TxMode,
    WriteScope,
)
from hesabketab.kernel.db.engine import LOCAL_CELL, DbRouter, async_engine
from hesabketab.kernel.db.guc import GUC_OPTION, UOW_TOKEN, UnregisteredGucError, configure_gucs
from hesabketab.kernel.db.retry import run_with_retry
from hesabketab.kernel.db.uow import AuditEntry, NestedUnitOfWorkError, UnitOfWork, record_audit_apart, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.modules import GucSpec
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router")]

Ctx = Callable[..., RequestContext]

INSERT_COMPANY = text("INSERT INTO core.company (tenant_id, code, name) VALUES (:t, :code, :name) RETURNING id")
COMPANY_CODES = text("SELECT code FROM core.company ORDER BY code")
CONTEXT = text(
    "SELECT core.current_tenant_id() AS tenant, current_setting('app.user_id') AS user_id,"
    " current_setting('app.request_id') AS request_id, current_setting('app.actor_via') AS actor_via,"
    " current_setting('statement_timeout') AS statement_timeout, current_setting('lock_timeout') AS lock_timeout,"
    " current_setting('transaction_read_only') AS read_only, current_setting('transaction_isolation') AS isolation"
)


class ProbeHappened(DomainEvent):
    EVENT_TYPE: ClassVar[str] = "core.probe.happened"
    company_id: UUID
    amount: str


async def add_company(uow: UnitOfWork, code: str) -> UUID:
    row = await uow.session.execute(INSERT_COMPANY, {"t": uow.tenant_id, "code": code, "name": f"شرکت {code}"})
    company_id = row.scalar_one()
    assert isinstance(company_id, UUID)
    return company_id


async def codes(ctx: RequestContext) -> list[str]:
    async with unit_of_work(ctx, TxMode.READ) as uow:
        return list((await uow.session.scalars(COMPANY_CODES)).all())


def rows(db: Database, query: str, *params: object) -> list[tuple[object, ...]]:
    with db.admin() as conn:
        return conn.execute(query, params).fetchall()


def audit_rows(db: Database, tenant: SeedTenant) -> list[tuple[object, ...]]:
    return rows(db, "SELECT action, outcome FROM core.audit_log WHERE tenant_id = %s ORDER BY seq", tenant.id)


# ---------------------------------------------------------------- زمینه و حالت تراکنش


async def test_context_reaches_the_database(tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    ctx = ctx_for(tenant_a.owner)
    async with unit_of_work(ctx, TxMode.WRITE) as uow:
        seen = (await uow.session.execute(CONTEXT)).one()
    assert seen.tenant == tenant_a.id
    assert seen.user_id == str(tenant_a.owner.user_id)
    assert (seen.request_id, seen.actor_via) == (ctx.request_id, "direct")
    assert (seen.statement_timeout, seen.lock_timeout) == ("15s", "5s")
    assert (seen.read_only, seen.isolation) == ("off", "read committed")


@pytest.mark.parametrize(("mode", "limit"), [(TxMode.READ, "15s"), (TxMode.REPORT, "1min")])
async def test_read_modes_are_read_only_in_the_database(
    tenant_a: SeedTenant, ctx_for: Ctx, mode: TxMode, limit: str
) -> None:
    async with unit_of_work(ctx_for(tenant_a.owner), mode, isolation=Isolation.REPEATABLE_READ) as uow:
        seen = (await uow.session.execute(CONTEXT)).one()
        assert not uow.writable
    assert (seen.read_only, seen.isolation, seen.statement_timeout) == ("on", "repeatable read", limit)
    with raises_problem(ErrorCode.TENANT_READ_ONLY):
        async with unit_of_work(ctx_for(tenant_a.owner), mode) as uow:
            await add_company(uow, "nope")


async def test_context_is_gone_after_commit(tenant_a: SeedTenant, ctx_for: Ctx, db_router: DbRouter) -> None:
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        backend = await uow.session.scalar(text("SELECT pg_backend_pid()"))
    async with db_router.primary.connect() as conn:
        after = (
            await conn.execute(
                text("SELECT pg_backend_pid(), core.current_tenant_id(), current_setting('app.user_id', true)")
            )
        ).one()
    assert after[0] == backend  # همان اتصال استخر
    assert after[1] is None
    assert not after[2]


@pytest.mark.inv("INV-TEN-03")
async def test_other_tenants_rows_are_invisible_and_unwritable(
    tenant_a: SeedTenant, tenant_b: SeedTenant, ctx_for: Ctx
) -> None:
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        for statement in (
            "SELECT id FROM core.company WHERE id = :id",
            "UPDATE core.company SET name = 'x' WHERE id = :id RETURNING id",
            "UPDATE core.branch SET name = 'x' WHERE company_id = :id RETURNING id",
        ):
            touched = await uow.session.execute(text(statement), {"id": tenant_b.company_id})
            assert touched.all() == [], statement
    with capture_logs() as logs, raises_problem(ErrorCode.INTERNAL_TENANT_ISOLATION):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await uow.session.execute(INSERT_COMPANY, {"t": tenant_b.id, "code": "leak", "name": "نفوذ"})
    assert [e["log_level"] for e in logs if e["event"] == "tenant_isolation_violation"] == ["critical"]
    assert await codes(ctx_for(tenant_b.owner)) == ["main"]


async def test_context_without_tenant_sees_no_tenant_rows(ctx_for: Ctx, tenant_a: SeedTenant) -> None:
    """مسیرهای سراسری هویت: زمینه هست ولی مستأجر ندارد؛ هیچ ردیف مستأجری دیده نمی‌شود."""
    anonymous = RequestContext(
        request_id="login-attempt", tenant=None, principal=Principal(kind="system", user_id=None)
    )
    async with unit_of_work(anonymous, TxMode.WRITE) as uow:
        assert (await uow.session.scalars(COMPANY_CODES)).all() == []
        with pytest.raises(RuntimeError, match="has no tenant"):
            _ = uow.tenant_id
        with pytest.raises(RuntimeError, match="needs a tenant"):
            uow.record_audit(AuditEntry(action="core.auth.login"))


# ---------------------------------------------------------------- ترتیب commit


async def test_commit_writes_events_audit_and_wakes_workers(db: Database, tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    ctx = ctx_for(tenant_a.owner, ip="192.0.2.7", user_agent="hk-test/1")
    order: list[str] = []

    async def count(table: str) -> object:
        query = text(f"SELECT count(*) FROM core.{table} WHERE request_id = :r")
        return await uow.session.scalar(query, {"r": ctx.request_id})

    async def complete() -> None:
        pending, audited = await count("outbox_event"), await count("audit_log")
        order.append(f"completion after {pending} events, {audited} audit rows")

    async def after_commit() -> None:
        visible = rows(db, "SELECT count(*) FROM core.audit_log WHERE request_id = %s", ctx.request_id)
        order.append(f"callback sees {visible[0][0]} committed audit rows")

    with psycopg.connect(db.admin_dsn, autocommit=True) as listener:
        listener.execute("LISTEN hk_wake")
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            company = await add_company(uow, "second")
            for amount in ("1500000", "2"):
                uow.record_event(
                    ProbeHappened(company_id=company, amount=amount),
                    aggregate_type="core.company", aggregate_id=company, company_id=company,
                )  # fmt: skip
            uow.record_audit(
                AuditEntry(action="core.company.create", resource_type="core.company", resource_id=company,
                           company_id=company, details={"changes": {"code": [None, "second"]}})
            )  # fmt: skip
            uow.record_audit(AuditEntry(action="core.company.update", reason="اصلاح نام"))
            uow.on_complete(complete)
            uow.run_after_commit(after_commit)
        notified = next(iter(listener.notifies(timeout=5, stop_after=1)))

    assert order == ["completion after 2 events, 0 audit rows", "callback sees 2 committed audit rows"]
    assert (notified.channel, notified.payload) == ("hk_wake", LOCAL_CELL)
    events = rows(
        db,
        "SELECT event_type, event_version, aggregate_id, company_id, payload, headers, actor_user_id"
        "  FROM core.outbox_event WHERE request_id = %s ORDER BY seq",
        ctx.request_id,
    )
    assert [e[4] for e in events] == [{"company_id": str(company), "amount": a} for a in ("1500000", "2")]
    assert events[0][:4] == ("core.probe.happened", 1, company, company)
    assert events[0][5:] == ({"correlation_id": ctx.request_id}, tenant_a.owner.user_id)
    audit = rows(
        db,
        "SELECT action, actor_kind, actor_user_id, host(ip), user_agent, resource_id, reason, details::text, tenant_id"
        "  FROM core.audit_log WHERE request_id = %s ORDER BY seq",
        ctx.request_id,
    )
    who = ("user", tenant_a.owner.user_id, "192.0.2.7", "hk-test/1")
    assert audit[0][:6] == ("core.company.create", *who, company)
    assert json.loads(str(audit[0][7])) == {"changes": {"code": [None, "second"]}}
    assert audit[1][:7] == ("core.company.update", *who, None, "اصلاح نام")
    assert {a[8] for a in audit} == {tenant_a.id}


async def test_rollback_drops_everything_buffered(db: Database, tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    called: list[str] = []

    async def after_commit() -> None:
        called.append("callback")

    async def request() -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            company = await add_company(uow, "ghost")
            uow.record_event(ProbeHappened(company_id=company, amount="1"), aggregate_type="x", aggregate_id=company)
            uow.record_audit(AuditEntry(action="core.company.create"))
            uow.run_after_commit(after_commit)
            raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        await request()
    assert called == []
    assert await codes(ctx_for(tenant_a.owner)) == ["main"]
    assert audit_rows(db, tenant_a) == []
    assert rows(db, "SELECT 1 FROM core.outbox_event WHERE tenant_id = %s", tenant_a.id) == []


async def test_error_raised_by_commit_is_mapped_like_a_statement_error(tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    """تریگر deferred `idem_assert_completed` در COMMIT خطا می‌دهد؛ همان نگاشت، بی callback و بی اثر."""
    called: list[str] = []

    async def after_commit() -> None:
        called.append("callback")

    with raises_problem(ErrorCode.INTERNAL_INVARIANT):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            uow.run_after_commit(after_commit)
            await add_company(uow, "late")
            await uow.session.execute(
                text(
                    "INSERT INTO core.idempotency_key"
                    " (tenant_id, principal_id, idem_key, method, route, request_hash, expires_at)"
                    " VALUES (:t, :p, 'commit-time-error-1', 'POST', '/x', sha256('x'), now() + interval '1 day')"
                ),
                {"t": tenant_a.id, "p": tenant_a.owner.user_id},
            )
            reached = True
    assert reached
    assert called == []
    assert await codes(ctx_for(tenant_a.owner)) == ["main"]


async def test_failing_callback_does_not_change_the_result(tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    async def broken() -> None:
        raise ConnectionError("cache is down")

    seen: list[list[str]] = []

    async def reads_again() -> None:  # UnitOfWork تازه پس از COMMIT مجاز است
        seen.append(await codes(ctx_for(tenant_a.owner)))

    with capture_logs() as logs:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await add_company(uow, "kept")
            uow.run_after_commit(broken)
            uow.run_after_commit(reads_again)
    assert [e["event"] for e in logs] == ["after_commit_failed"]
    assert seen == [["kept", "main"]]


# ---------------------------------------------------------------- savepoint و تودرتو


async def test_savepoint_rolls_back_its_own_buffer_only(db: Database, tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    called: list[str] = []

    def callback(name: str) -> Callable[[], object]:
        async def run() -> None:
            called.append(name)

        return run

    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:

        async def step(code: str) -> None:
            company = await add_company(uow, code)
            uow.record_event(ProbeHappened(company_id=company, amount=code), aggregate_type="x", aggregate_id=company)
            uow.record_audit(AuditEntry(action=f"core.company.{code}"))
            uow.run_after_commit(callback(code))  # type: ignore[arg-type]

        await step("outer")
        with raises_problem(ErrorCode.COMPANY_CODE_TAKEN):
            async with uow.savepoint():
                await step("dropped")
                async with uow.savepoint():
                    await step("inner_of_dropped")
                await add_company(uow, "main")  # کد تکراری: خطای پایگاه داده درون savepoint
        with raises_problem(ErrorCode.RESOURCE_NOT_FOUND):
            async with uow.savepoint():
                await step("dropped_by_python")
                raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        async with uow.savepoint(), uow.savepoint():
            await step("nested")
        await step("last")

    kept = ["outer", "nested", "last"]
    assert await codes(ctx_for(tenant_a.owner)) == sorted([*kept, "main"])
    assert [a for a, _ in audit_rows(db, tenant_a)] == [f"core.company.{c}" for c in kept]
    published = rows(
        db, "SELECT payload->>'amount' FROM core.outbox_event WHERE tenant_id = %s ORDER BY seq", tenant_a.id
    )
    assert [p for (p,) in published] == kept
    assert called == kept


async def test_nested_unit_of_work_in_the_same_task_raises(tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    ctx = ctx_for(tenant_a.owner)
    async with unit_of_work(ctx, TxMode.WRITE) as uow:
        await add_company(uow, "outer")
        with pytest.raises(NestedUnitOfWorkError):
            async with unit_of_work(ctx, TxMode.READ):
                pytest.fail("a second transaction was opened")
        assert await asyncio.create_task(codes(ctx)) == ["main"]  # task دیگر تراکنش خودش را دارد
        await add_company(uow, "still_open")
    assert await codes(ctx) == ["main", "outer", "still_open"]


async def test_two_completion_steps_are_refused(uow: UnitOfWork) -> None:
    async def nothing() -> None: ...

    uow.on_complete(nothing)
    with pytest.raises(RuntimeError, match="already has a completion step"):
        uow.on_complete(nothing)


# ---------------------------------------------------------------- لغو درخواست


async def test_cancelled_request_rolls_back_and_returns_a_clean_connection(
    db: Database, tenant_a: SeedTenant, ctx_for: Ctx, db_router: DbRouter
) -> None:
    ctx = ctx_for(tenant_a.owner)
    started = asyncio.Event()

    async def slow_request() -> None:
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            await add_company(uow, "cancelled")
            uow.record_audit(AuditEntry(action="core.company.create"))
            started.set()
            await uow.session.execute(text("SELECT pg_sleep(30)"))

    for _ in range(3):
        started.clear()
        request = asyncio.create_task(slow_request())
        await started.wait()
        await asyncio.sleep(0.05)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(request, timeout=5)
    assert db_router.primary.pool.checkedout() == 0  # type: ignore[attr-defined]
    assert await codes(ctx) == ["main"]
    assert audit_rows(db, tenant_a) == []
    async with db_router.primary.connect() as conn:
        assert (await conn.execute(text("SELECT core.current_tenant_id()"))).scalar_one() is None
    busy = rows(
        db,
        "SELECT state, query FROM pg_stat_activity WHERE datname = current_database() AND usename = 'hk_app'"
        " AND state <> 'idle'",
    )
    assert busy == []


@pytest.mark.inv("INV-ARCH-06")
async def test_a_request_cancelled_while_connecting_leaves_no_backend(app_settings: Settings, db: Database) -> None:
    """لغو وسط ورود به پایگاه داده: بی زباله‌روبی پایتون هم اتصال نیمه‌باز نمی‌ماند."""

    def backends() -> int:
        found = rows(db, "SELECT count(*) FROM pg_stat_activity WHERE application_name = 'hk-probe-cancel'")
        assert isinstance(found[0][0], int)
        return found[0][0]

    dsn = app_settings.resolve_dsn(app_settings.database.url_primary)
    engine = async_engine(dsn, prepare_threshold=5, pool_size=20, application_name="hk-probe-cancel")

    async def connect() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))

    left = -1
    gc.collect()
    gc.disable()  # بی این، زباله‌روبی گاهی نشت را پیش از شمارش پنهان می‌کند
    try:
        for delay in range(20):
            task = asyncio.create_task(connect())
            await asyncio.sleep(delay * 0.0005)
            task.cancel()
            await asyncio.wait({task})
        # لغوی که وسط پس دادن اتصال برسد کار را زودتر از خود پس دادن تمام می‌کند (`shield` در SQLAlchemy) و `dispose` به
        # اتصالی که هنوز پس داده نشده دست نمی‌زند
        async with asyncio.timeout(5):
            while engine.pool.checkedout():  # type: ignore[attr-defined]  # noqa: ASYNC110 — استخر رویداد ندارد
                await asyncio.sleep(0.001)
        await engine.dispose()
        for _ in range(50):
            if (left := backends()) == 0:
                break
            await asyncio.sleep(0.02)
    finally:
        gc.enable()
    assert left == 0


# ---------------------------------------------------------------- خطای پنهان‌شده


@pytest.mark.parametrize("buffered", [True, False], ids=["with_audit", "nothing_buffered"])
async def test_an_error_swallowed_outside_a_savepoint_never_looks_like_success(
    db: Database, tenant_a: SeedTenant, ctx_for: Ctx, buffered: bool
) -> None:
    """COMMIT تراکنش باطل در PostgreSQL بی خطا ROLLBACK است؛ سرویس نباید موفق برگردد و کار پس از commit اجرا شود."""
    ran: list[str] = []

    async def after() -> None:
        ran.append("after")

    async def careless_service(uow: UnitOfWork) -> None:
        uow.run_after_commit(after)
        await add_company(uow, "lost")
        if buffered:
            uow.record_audit(AuditEntry(action="core.company.create"))
        with contextlib.suppress(DBAPIError):
            await add_company(uow, "lost")

    with pytest.raises(RuntimeError, match=r"swallowed outside uow\.savepoint"):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await careless_service(uow)
    assert ran == []
    assert await codes(ctx_for(tenant_a.owner)) == ["main"]
    assert audit_rows(db, tenant_a) == []


async def test_an_error_swallowed_inside_a_savepoint_block_is_refused_there(tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    async def add_again(uow: UnitOfWork) -> None:
        with contextlib.suppress(DBAPIError):
            await add_company(uow, "kept")

    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        await add_company(uow, "kept")
        with pytest.raises(RuntimeError, match=r"swallowed outside uow\.savepoint"):
            async with uow.savepoint():
                await add_again(uow)
        await add_company(uow, "after")  # برگشت savepoint تراکنش را سالم کرده است
    assert await codes(ctx_for(tenant_a.owner)) == ["after", "kept", "main"]


@pytest.mark.parametrize(
    ("statement", "params"),
    [
        ("SELECT CAST(:v AS uuid)", {"v": "not-a-uuid"}),
        ("SELECT CAST(:v AS integer)", {"v": "99999999999"}),
        ("SELECT CAST(:v AS date)", {"v": "2026-13-45"}),
        ("SELECT CAST(:v AS date)", {"v": "yesterdayish"}),
        ("SELECT CAST(:v AS text)", {"v": "a\x00b"}),
        ("SELECT CAST(:v AS text)", {"v": "a\ud800b"}),
        ("SELECT CAST(:v AS jsonb)", {"v": '"\\u0000"'}),
        ("SELECT CAST(repeat('x', 5) AS varchar(3)) || CAST(:v AS numeric(3, 1))", {"v": "12345"}),
    ],
    ids=["uuid", "integer", "date_range", "date_text", "nul", "surrogate", "json_nul", "numeric"],
)
async def test_a_value_the_database_refuses_is_a_validation_error(
    tenant_a: SeedTenant, ctx_for: Ctx, statement: str, params: dict[str, str]
) -> None:
    """مقداری که از DTO گذشته ولی نوع ستون نمی‌پذیرد ۴۲۲ است، نه ۵۰۰."""
    with capture_logs() as logs, raises_problem(ErrorCode.VALIDATION_FAILED):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await uow.session.execute(text(statement), params)
    assert [e["event"] for e in logs] == ["db_value_refused"]


# ---------------------------------------------------------------- برخورد هم‌زمان


async def test_serialization_conflicts_are_retried_until_every_increment_counts(
    tenant_a: SeedTenant, ctx_for: Ctx
) -> None:
    ctx = ctx_for(tenant_a.owner)
    read = text("SELECT legal_name FROM core.company WHERE id = :id")
    write = text("UPDATE core.company SET legal_name = :v WHERE id = :id")
    attempts: list[int] = []

    async def increment(index: int) -> None:
        async def attempt() -> None:
            attempts.append(index)
            async with unit_of_work(ctx, TxMode.WRITE, isolation=Isolation.REPEATABLE_READ) as uow:
                current = await uow.session.scalar(read, {"id": tenant_a.company_id})
                await asyncio.sleep(0.02)
                await uow.session.execute(write, {"id": tenant_a.company_id, "v": str(int(current or 0) + 1)})

        await run_with_retry(attempt, retry_safe=True)

    assert failures(await race(3, increment)) == []
    async with unit_of_work(ctx, TxMode.READ) as uow:
        assert await uow.session.scalar(read, {"id": tenant_a.company_id}) == "3"
    assert len(attempts) > 3


async def test_conflict_without_retry_is_409(tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    ctx = ctx_for(tenant_a.owner)

    async def rename(index: int) -> None:
        async def attempt() -> None:
            async with unit_of_work(ctx, TxMode.WRITE, isolation=Isolation.REPEATABLE_READ) as uow:
                await uow.session.scalar(COMPANY_CODES)
                await asyncio.sleep(0.05)
                rename_one = text("UPDATE core.company SET name = :n WHERE id = :id")
                await uow.session.execute(rename_one, {"n": f"n{index}", "id": tenant_a.company_id})

        await run_with_retry(attempt, retry_safe=False)

    problems = failures(await race(2, rename))
    assert [p.code for p in problems if isinstance(p, ProblemError)] == [ErrorCode.CONCURRENCY_CONFLICT]


async def test_deadlock_is_detected_and_retried(tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    ctx = ctx_for(tenant_a.owner)
    async with unit_of_work(ctx, TxMode.WRITE) as uow:
        pair = [await add_company(uow, "x"), await add_company(uow, "y")]
    touch = text("UPDATE core.company SET name = name || '.' WHERE id = :id")

    async def cross(index: int) -> None:
        async def attempt() -> None:
            async with unit_of_work(ctx, TxMode.WRITE) as uow:
                for company in pair if index else reversed(pair):
                    await uow.session.execute(touch, {"id": company})
                    await asyncio.sleep(0.1)

        await run_with_retry(attempt, retry_safe=True)

    assert failures(await race(2, cross)) == []
    async with unit_of_work(ctx, TxMode.READ) as uow:
        names = await uow.session.scalars(text("SELECT name FROM core.company WHERE code IN ('x','y') ORDER BY code"))
        assert names.all() == ["شرکت x..", "شرکت y.."]


async def test_timeouts_have_their_own_codes(tenant_a: SeedTenant, ctx_for: Ctx, db: Database) -> None:
    ctx = ctx_for(tenant_a.owner)
    with raises_problem(ErrorCode.REQUEST_TIMEOUT):
        async with unit_of_work(ctx, TxMode.READ, statement_timeout=timedelta(milliseconds=50)) as uow:
            await uow.session.execute(text("SELECT pg_sleep(5)"))
    with db.admin() as holder:
        holder.execute("SELECT 1 FROM core.company WHERE id = %s FOR UPDATE", (tenant_a.company_id,))
        with raises_problem(ErrorCode.CONCURRENCY_LOCKED) as locked:
            async with unit_of_work(ctx, TxMode.WRITE) as uow:
                await uow.session.execute(
                    text("SELECT 1 FROM core.company WHERE id = :id FOR UPDATE NOWAIT"), {"id": tenant_a.company_id}
                )
    assert locked.value.headers["Retry-After"] == "2"


# ---------------------------------------------------------------- مستأجر غیرفعال


async def test_stale_status_is_stopped_by_the_database_fence(db: Database, tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    """وضعیت کش‌شده تا ۳۰ ثانیه کهنه است: برنامه فکر می‌کند فعال است و پایگاه داده نوشتن را رد می‌کند."""
    tenants.set_status(db, tenant_a, TenantStatus.SUSPENDED)
    with raises_problem(ErrorCode.TENANT_READ_ONLY) as caught:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            assert uow.writable
            await add_company(uow, "late")
    assert caught.value.params == {"status": "suspended"}


@pytest.mark.parametrize(
    "scope",
    [
        None,
        WriteScope.job(uuid7(), uuid7()),
        WriteScope.delivery(uuid7(), "core.probe", "worker-1"),
        WriteScope.route("core.support_grant"),
        WriteScope.desired_state(),
    ],
    ids=lambda s: s.kind if s else "none",
)
async def test_read_only_tenant_needs_a_real_write_scope(
    db: Database, tenant_a: SeedTenant, ctx_for: Ctx, scope: WriteScope | None
) -> None:
    """حوزهٔ ادعایی کافی نیست: کار، تحویل یا مسیر باید واقعی و در فهرست مجاز باشد."""
    ref = tenants.set_status(db, tenant_a, TenantStatus.READ_ONLY)
    ctx = ctx_for(tenant_a.owner, tenant=ref)
    assert await codes(ctx) == ["main"]
    with raises_problem(ErrorCode.TENANT_READ_ONLY):
        async with unit_of_work(ctx, TxMode.WRITE, write_scope=scope) as uow:
            assert uow.writable is (scope is not None)
            await add_company(uow, "blocked")


# ---------------------------------------------------------------- ممیزی رد و شکست


async def test_denied_audit_survives_the_rollback(db: Database, tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    with raises_problem(ErrorCode.AUTH_FORBIDDEN):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await add_company(uow, "denied")
            uow.record_audit(AuditEntry(action="core.company.create"))
            async with uow.savepoint():
                uow.record_audit(AuditEntry(action="core.company.delete", outcome="denied"))
                raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
    assert audit_rows(db, tenant_a) == [("core.company.delete", "denied")]
    assert await codes(ctx_for(tenant_a.owner)) == ["main"]


async def test_denied_audit_of_a_read_goes_to_its_own_transaction(
    db: Database, tenant_a: SeedTenant, ctx_for: Ctx
) -> None:
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        uow.record_audit(AuditEntry(action="core.member.read", outcome="denied"))
        with pytest.raises(RuntimeError, match="needs a WRITE unit of work"):
            uow.record_audit(AuditEntry(action="core.member.read"))
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        uow.record_audit(AuditEntry(action="core.member.invite", outcome="failed"))
        uow.record_audit(AuditEntry(action="core.member.update"))
    assert audit_rows(db, tenant_a) == [
        ("core.member.read", "denied"),
        ("core.member.update", "success"),
        ("core.member.invite", "failed"),
    ]


async def test_unwritable_denied_audit_never_hides_the_error(db: Database, tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    ref = tenants.set_status(db, tenant_a, TenantStatus.SUSPENDED)
    with capture_logs() as logs, raises_problem(ErrorCode.AUTH_FORBIDDEN):
        async with unit_of_work(ctx_for(tenant_a.owner, tenant=ref), TxMode.WRITE) as uow:
            uow.record_audit(AuditEntry(action="core.company.create", outcome="denied"))
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
    assert [(e["event"], e["actions"]) for e in logs] == [("audit_apart_failed", ["core.company.create"])]


async def test_a_retried_request_records_its_denial_once(db: Database, tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    """ردیف رد و شکست تلاش‌های برگشته نوشته نمی‌شود؛ فقط تلاش آخر، چه موفق و چه ناموفق."""
    for conflicts, expected in ((2, "success"), (3, "failure")):
        ctx = ctx_for(tenant_a.owner)
        attempts: list[int] = []

        async def attempt(limit: int = conflicts, ctx: RequestContext = ctx, seen: list[int] = attempts) -> None:
            seen.append(1)
            async with unit_of_work(ctx, TxMode.WRITE) as uow:
                uow.record_audit(AuditEntry(action="core.member.read", outcome="denied"))
                if len(seen) <= limit:
                    await uow.session.execute(text("DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '40001'; END $$"))

        if expected == "success":
            await run_with_retry(attempt, retry_safe=True)
        else:
            with raises_problem(ErrorCode.CONCURRENCY_CONFLICT):
                await run_with_retry(attempt, retry_safe=True)
        assert len(attempts) == 3
        recorded = rows(db, "SELECT count(*) FROM core.audit_log WHERE request_id = %s", ctx.request_id)
        assert recorded == [(1,)], expected


async def test_unstorable_text_never_loses_an_audit_row(db: Database, tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    ctx = ctx_for(tenant_a.owner, ip="fe80::1%eth0", user_agent="agent\x00")
    hostile = AuditEntry(
        action="core.member.read", outcome="denied", reason="\x00\ud800" + "x" * 5000, details={"q\x00": ["\udfff"]}
    )
    with raises_problem(ErrorCode.AUTH_FORBIDDEN):
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            uow.record_audit(hostile)
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
    query = "SELECT reason, details, host(ip), user_agent FROM core.audit_log WHERE request_id = %s"
    ((reason, details, ip, user_agent),) = rows(db, query, ctx.request_id)
    assert reason == "\ufffd\ufffd" + "x" * 1998
    assert json.loads(str(details)) == {"q\ufffd": ["\ufffd"]}
    assert (ip, user_agent) == ("fe80::1", "agent\ufffd")


# ---------------------------------------------------------------- پشتیبانی به‌جای کاربر


async def test_support_work_that_cannot_be_audited_is_refused(db: Database, tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    """حصار نوشتن ردیف جدا را در مستأجر فقط‌خواندنی رد می‌کند: لاگ جای آن را پر می‌کند و پشتیبانی پاسخی نمی‌گیرد."""
    support = open_support_session(db, tenant_a, "read_only")
    ref = tenants.set_status(db, tenant_a, TenantStatus.READ_ONLY)
    ctx = ctx_for(tenant_a.owner, tenant=ref, impersonation=support)
    entry = AuditEntry(action="core.member.read", outcome="denied", resource_id=tenant_a.company_id)
    with capture_logs() as logs, raises_problem(ErrorCode.INTERNAL_INVARIANT):
        async with unit_of_work(ctx, TxMode.READ) as uow:
            uow.record_audit(entry)
    (event,) = [e for e in logs if e["event"] == "audit_apart_failed"]
    assert (
        dict(event)
        | {
            "code": "core.tenant.read_only",
            "actions": ["core.member.read"],
            "outcomes": ["denied"],
            "resource_ids": [str(tenant_a.company_id)],
            "request_id": ctx.request_id,
            "tenant_id": str(tenant_a.id),
            "user_id": str(tenant_a.owner.user_id),
            "impersonation_session_id": str(support.session_id),
            "act_staff_id": str(support.staff_id),
        }
        == event
    )
    async with unit_of_work(ctx_for(tenant_a.owner, tenant=ref), TxMode.READ) as uow:  # کار خود کاربر می‌ماند
        uow.record_audit(entry)
    with raises_problem(ErrorCode.TENANT_READ_ONLY):
        await record_audit_apart(ctx, [entry])


async def test_support_session_is_checked_in_every_transaction(
    db: Database, tenant_a: SeedTenant, ctx_for: Ctx
) -> None:
    support = open_support_session(db, tenant_a, "read_only")
    ctx = ctx_for(tenant_a.owner, impersonation=support)
    assert await codes(ctx) == ["main"]
    with raises_problem(ErrorCode.TENANT_READ_ONLY):
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            await add_company(uow, "by_support")
    # ادعای جعلی read_write برای نشستی که پایگاه داده فقط‌خواندنی می‌داند
    forged = Impersonation(support.session_id, support.staff_id, support.grantee_kind, "read_write")
    with raises_problem(ErrorCode.AUTH_FORBIDDEN):
        async with unit_of_work(ctx_for(tenant_a.owner, impersonation=forged), TxMode.WRITE):
            pytest.fail("a read-only support session opened a writable transaction")
    await record_audit_apart(ctx, [AuditEntry(action="core.support_access.request")])
    recorded = rows(
        db,
        "SELECT actor_kind, act_staff_id, impersonation_session_id FROM core.audit_log WHERE request_id = %s",
        ctx.request_id,
    )
    assert recorded == [("platform_staff", support.staff_id, support.session_id)]
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:  # مالک رضایت را پس می‌گیرد
        await uow.session.execute(
            text("UPDATE core.support_access_grant SET revoked_at = now(), revoked_by = granted_by")
        )
    with raises_problem(ErrorCode.IMPERSONATION_ENDED):
        await codes(ctx)


async def test_approved_support_session_may_write(db: Database, tenant_a: SeedTenant, ctx_for: Ctx) -> None:
    ctx = ctx_for(tenant_a.owner, impersonation=open_support_session(db, tenant_a, "read_write"))
    async with unit_of_work(ctx, TxMode.WRITE) as uow:
        await add_company(uow, "fixed")
        uow.record_audit(AuditEntry(action="core.company.create"))
    assert await codes(ctx) == ["fixed", "main"]


# ---------------------------------------------------------------- پرچم‌های تراکنشی


async def test_module_guc_is_transaction_local_and_registered(
    tenant_a: SeedTenant, ctx_for: Ctx, db_router: DbRouter
) -> None:
    configure_gucs([GucSpec("hk.probe_flag", "on")])
    try:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await uow.set_registered_guc("hk.probe_flag", "on")
            assert await uow.session.scalar(text("SELECT current_setting('hk.probe_flag')")) == "on"
            for name, value in (("hk.probe_flag", "off"), ("hk.other", "on"), ("app.tenant_id", str(uuid7()))):
                with pytest.raises(UnregisteredGucError):
                    await uow.set_registered_guc(name, value)
        async with db_router.primary.connect() as conn:
            assert not (await conn.execute(text("SELECT current_setting('hk.probe_flag', true)"))).scalar_one()
        # پرچمی که از راه دیگری روی اتصال مانده باشد به تراکنش بعدی نمی‌رسد
        async with db_router.primary.connect() as conn:
            for name in ("hk.probe_flag", "app.system_role_sync"):
                leak = text(f"SELECT set_config('{name}', 'on', false)")
                await conn.execute(leak.execution_options(**{GUC_OPTION: UOW_TOKEN}))
            backend = await conn.scalar(text("SELECT pg_backend_pid()"))
            await conn.commit()
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            seen = "SELECT pg_backend_pid(), current_setting('hk.probe_flag'), current_setting('app.system_role_sync')"
            assert tuple((await uow.session.execute(text(seen))).one()) == (backend, "", "")
        async with db_router.primary.connect() as conn:
            await conn.invalidate()
    finally:
        configure_gucs([])


@pytest.mark.parametrize(
    "statement",
    ["SET app.tenant_id = 'x'", "set search_path = core", "SELECT set_config('app.tenant_id', 'x', true)", "RESET ALL"],
)
async def test_no_other_code_may_set_session_state(uow: UnitOfWork, statement: str) -> None:
    with pytest.raises(UnregisteredGucError):
        await uow.session.execute(text(statement))
