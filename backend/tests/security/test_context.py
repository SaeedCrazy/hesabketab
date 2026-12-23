"""زمینهٔ مستأجر: بی زمینه هیچ ردیفی دیده یا نوشته نمی‌شود (INV-ARCH-05، INV-TEN-03) و زمینه هرگز میان تراکنش‌ها،
کلاینت‌ها یا اتصال‌های استخر نشت نمی‌کند (INV-ARCH-06، INV-TEN-08؛ R-07، ADR 0001) — از راه PgBouncer در حالت
transaction، با prepared statement پروتکلی psycopg و خود `unit_of_work`.

آزمون‌های PgBouncer فقط وقتی اجرا می‌شوند که `HK_TEST_PGBOUNCER_DSN` تنظیم شده باشد: DSN نقش `hk_app` به PgBouncer با
`pool_mode=transaction` و ورودی `*` در `[databases]` (نام پایگاه داده را آزمون عوض می‌کند). راه‌اندازی:
docs/runbooks/dev-setup.md.
"""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterator
from datetime import timedelta
from typing import cast

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from psycopg.conninfo import make_conninfo
from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncConnection
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.tenants import SeedTenant, open_support_session

from hesabketab.kernel.context import RequestContext, TxMode, WriteScope
from hesabketab.kernel.db import uow as uow_module
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.settings import Settings

PGBOUNCER_DSN = os.environ.get("HK_TEST_PGBOUNCER_DSN", "")

pytestmark = pytest.mark.db


def through_pgbouncer[F: Callable[..., object]](test: F) -> F:
    skip = pytest.mark.skipif(not PGBOUNCER_DSN, reason="HK_TEST_PGBOUNCER_DSN not set (PgBouncer transaction mode)")
    return cast("F", pytest.mark.pgbouncer(skip(test)))


CLIENTS = 5
# شمار طرح‌های عمومی و سفارشی statementهای پارامتردار همین backend (بی خودِ این پرس‌وجو)
PLAN_COUNTS = (
    "SELECT coalesce(sum(generic_plans), 0), coalesce(sum(custom_plans), 0) FROM pg_prepared_statements"
    " WHERE cardinality(parameter_types) > 0 AND statement NOT LIKE '%pg_prepared_statements%'"
)
MODULES = ("core", "ledger", "pos")
BACKEND = text("SELECT pg_backend_pid()")
CURRENT_TENANT = text("SELECT core.current_tenant_id()")
VISIBLE_COMPANIES = text("SELECT id FROM core.company")
# هر GUC که UnitOfWork می‌گذارد؛ `test_every_context_setting_is_checked` کامل بودن فهرست را می‌سنجد
CONTEXT_GUCS = (
    "app.tenant_id",
    "app.user_id",
    "app.request_id",
    "app.actor_via",
    "app.impersonation_session_id",
    "app.job_lock_token",
    "app.worker_id",
    "app.system_role_sync",
    "hk.tenant_write_scope",
)
CONTEXT_LEFT = text(
    f"SELECT {', '.join(f"nullif(current_setting('{name}', true), '')" for name in CONTEXT_GUCS)},"
    " nullif(current_setting('statement_timeout'), :statement_timeout),"
    " nullif(current_setting('lock_timeout'), :lock_timeout)"
)
SERVER_TIMEOUTS = text("SELECT current_setting('statement_timeout'), current_setting('lock_timeout')")
PROBE = (
    "SELECT pg_backend_pid(), core.current_tenant_id()::text, current_setting('app.user_id', true),"
    " current_setting('hk.tenant_write_scope', true), current_setting('app.actor_via', true),"
    " current_setting('statement_timeout')"
)
SET_CONTEXT = (
    "SELECT set_config('app.tenant_id', %s, true), set_config('app.user_id', %s, true),"
    " set_config('hk.tenant_write_scope', 'route:probe', true), set_config('app.actor_via', 'assistant', true),"
    " set_config('statement_timeout', '4321ms', true)"
)


def _bouncer_dsn(database: str) -> str:
    return make_conninfo(PGBOUNCER_DSN, dbname=database)


@pytest.fixture(scope="module")
def bouncer_clients(data_plane_db: tuple[str, str]) -> Iterator[list[psycopg.Connection[tuple[object, ...]]]]:
    conns = [psycopg.connect(_bouncer_dsn(data_plane_db[0]), prepare_threshold=0) for _ in range(CLIENTS)]
    try:
        role = conns[0].execute("SELECT current_user").fetchone()
        assert role == ("hk_app",), "HK_TEST_PGBOUNCER_DSN must log in as the runtime role hk_app"
        mode = conns[0].execute("SHOW plan_cache_mode").fetchone()
        assert mode == ("force_custom_plan",)
        conns[0].rollback()  # تراکنش ضمنی بررسی‌ها بسته شود؛ هر گام آزمون تراکنش تازهٔ خودش را دارد
        yield conns
    finally:
        for conn in conns:
            conn.close()


ops = st.lists(
    st.tuples(st.integers(0, CLIENTS - 1), st.one_of(st.none(), st.uuids().map(str))), min_size=2, max_size=30
)


@pytest.mark.inv("INV-ARCH-06", "INV-TEN-08")
@through_pgbouncer
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(sequence=ops)
def test_property_no_context_leak_under_interleaving(
    bouncer_clients: list[psycopg.Connection[tuple[object, ...]]], sequence: list[tuple[int, str | None]]
) -> None:
    """هر تراکنش فقط context خودش را می‌بیند؛ تراکنش بی‌context هیچ چیز از تراکنش قبلی همان backend نمی‌بیند."""
    clients_by_backend: dict[object, set[int]] = defaultdict(set)
    for client, tenant in sequence:
        conn = bouncer_clients[client]
        assert conn.info.transaction_status == psycopg.pq.TransactionStatus.IDLE  # نه savepoint درون تراکنش باز
        with conn.transaction():
            if tenant is not None:
                conn.execute(SET_CONTEXT, (tenant, str(uuid.uuid4())))
            row = conn.execute(PROBE).fetchone()
        assert row is not None
        pid, seen_tenant, user_id, scope, actor_via, timeout = row
        clients_by_backend[pid].add(client)
        if tenant is None:
            assert seen_tenant is None
            assert not user_id
            assert not scope
            assert not actor_via
            assert timeout != "4321ms"
        else:
            assert seen_tenant == tenant
            assert (scope, actor_via, timeout) == ("route:probe", "assistant", "4321ms")


@through_pgbouncer
def test_backends_really_are_shared(bouncer_clients: list[psycopg.Connection[tuple[object, ...]]]) -> None:
    """بدون اشتراک backend، آزمون نشت بی‌معنا بود: دست‌کم یک backend به بیش از یک کلاینت خدمت می‌دهد."""
    served: dict[object, set[int]] = defaultdict(set)
    for _ in range(4):
        for i, conn in enumerate(bouncer_clients):
            with conn.transaction():
                pid = conn.execute("SELECT pg_backend_pid()").fetchone()
            served[pid].add(i)
    assert any(len(clients) > 1 for clients in served.values()), dict(served)


@through_pgbouncer
def test_pgbouncer_prepared_statements(data_plane_db: tuple[str, str]) -> None:
    """۰۱ §۵-۱۲-۱: psycopg با prepared statement پروتکلی از PgBouncer (max_prepared_statements) بی‌خطا کار می‌کند
    و طرح سفارشی (force_custom_plan) می‌ماند."""
    dsn = _bouncer_dsn(data_plane_db[0])
    for threshold in (0, 5):
        conns = [psycopg.connect(dsn, prepare_threshold=threshold) for _ in range(CLIENTS)]
        try:
            for round_no in range(20):
                for conn in conns:
                    with conn.transaction():
                        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(uuid.uuid4()),))
                        row = conn.execute(
                            "SELECT count(*) FROM core.permission WHERE module = %s", (MODULES[round_no % 3],)
                        ).fetchone()
                        assert row is not None
            with conns[0].transaction():
                plans = conns[0].execute(PLAN_COUNTS).fetchone()
        finally:
            for conn in conns:
                conn.close()
        assert plans is not None
        assert plans[0] == 0, "generic plan used despite plan_cache_mode = force_custom_plan for hk_app"


@pytest.fixture
def bouncer_settings(app_settings: Settings, db: Database, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("HK_T_APP_DSN", _bouncer_dsn(db.name))
    return app_settings


def test_every_context_setting_is_checked() -> None:
    """GUC تازه‌ای که UnitOfWork بگذارد باید در `CONTEXT_LEFT` هم بیاید، و هیچ‌کدام سطح نشست نیست (`false`)."""
    statement = str(uow_module._context_statement(("hk.probe_flag",)))
    settings_made = re.findall(r"set_config\('([a-z_.]+)', [^,]+, (true|false)\)", statement)
    assert {name for name, _ in settings_made} == {*CONTEXT_GUCS, "statement_timeout", "lock_timeout"}
    assert statement.count("set_config(") == statement.count(", true)") == len(settings_made) + 1
    assert ", true)" in str(uow_module._SET_ONE)


async def full_context(
    db: Database, tenant: SeedTenant, ctx_for: Callable[..., RequestContext], *, fail: bool = False
) -> None:
    """چند تراکنش که روی هم هر GUC زمینه را با مقداری جز پیش‌فرض می‌گذارند."""
    support = open_support_session(db, tenant, "read_write")
    scopes = (WriteScope.job(uuid7(), uuid7()), WriteScope.delivery(uuid7(), "core.probe", "worker-1"))
    plans: list[tuple[dict[str, object], WriteScope | None]] = [
        ({"actor_via": "assistant", "impersonation": support}, None),
        *(({}, scope) for scope in scopes),
    ]
    for overrides, scope in plans:
        try:
            async with unit_of_work(
                ctx_for(tenant.owner, **overrides),
                TxMode.WRITE,
                write_scope=scope,
                statement_timeout=timedelta(milliseconds=4321),
            ) as uow:
                assert await uow.session.scalar(CURRENT_TENANT) == tenant.id
                if fail:
                    raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        except ProblemError:
            assert fail


@pytest.mark.inv("INV-ARCH-06", "INV-TEN-08")
@pytest.mark.parametrize("fail", [False, True], ids=["commit", "rollback"])
async def test_a_unit_of_work_leaves_no_context_behind(
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    ctx_for: Callable[..., RequestContext],
    db_router: DbRouter,
    fail: bool,
) -> None:
    """هر اتصال استخر پس از commit، شکست و تراکنش فقط‌خواندنی از همهٔ GUCهای زمینه پاک است."""
    async with db_router.primary.connect() as conn:
        limits = (await conn.execute(SERVER_TIMEOUTS)).one()
    for tenant, mode in ((tenant_a, TxMode.WRITE), (tenant_b, TxMode.READ), (tenant_a, TxMode.REPORT)):
        async with unit_of_work(ctx_for(tenant.owner), mode) as uow:
            used = await uow.session.scalar(BACKEND)
        await full_context(db, tenant, ctx_for, fail=fail)
        async with db_router.primary.connect() as probe:
            assert (await probe.execute(BACKEND)).scalar_one() == used  # استخر همان اتصال را پس می‌دهد
            await assert_clean(probe, limits)


async def assert_clean(conn: AsyncConnection, limits: Row[tuple[str, str]]) -> None:
    row = (await conn.execute(CONTEXT_LEFT, {"statement_timeout": limits[0], "lock_timeout": limits[1]})).one()
    assert not any(row), tuple(row)
    await conn.rollback()


@pytest.mark.inv("INV-ARCH-06", "INV-TEN-08")
@through_pgbouncer
@pytest.mark.usefixtures("bouncer_settings")
async def test_unit_of_work_does_not_leak_through_pgbouncer(
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    ctx_for: Callable[..., RequestContext],
    db_router: DbRouter,
) -> None:
    """۱۲۰ تراکنش هم‌زمان دو مستأجر روی چند backend مشترک، با شکست و لغو در میانشان، و زمینهٔ کامل پشتیبانی و کار."""
    tenants = (tenant_a, tenant_b)
    async with db_router.primary.connect() as conn:
        limits = (await conn.execute(SERVER_TIMEOUTS)).one()

    async def request(i: int) -> str:
        tenant = tenants[i % 2]
        async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE if i % 3 else TxMode.READ) as uow:
            for _ in range(3):
                assert await uow.session.scalar(CURRENT_TENANT) == tenant.id
                assert (await uow.session.scalars(VISIBLE_COMPANIES)).all() == [tenant.company_id]
                await asyncio.sleep(0.001 * (i % 3))
            if i % 10 == 9:
                raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return "committed"

    async def cancelled(i: int) -> str:
        task = asyncio.create_task(request(i))
        await asyncio.sleep(0.002 * (i % 5))
        task.cancel()
        try:
            return await task
        except asyncio.CancelledError:
            return "cancelled"

    results = await race(120, lambda i: cancelled(i) if i % 10 == 5 else request(i))
    assert [r for r in results if isinstance(r, Exception) and not isinstance(r, ProblemError)] == []
    assert sum(isinstance(r, ProblemError) for r in results) == 12
    assert results.count("committed") >= 96
    for tenant in tenants:
        await full_context(db, tenant, ctx_for)
        await full_context(db, tenant, ctx_for, fail=True)
    async with db_router.primary.connect() as conn:
        for _ in range(8):
            await assert_clean(conn, limits)


# ---------------------------------------------------------------- بی زمینه


@pytest.mark.inv("INV-ARCH-05", "INV-TEN-03")
def test_no_context_read_returns_nothing(db: Database, tenant_a: SeedTenant) -> None:
    with db.connect("hk_app") as conn:
        for table in ("core.company", "core.branch", "core.role", "core.tenant_membership", "core.audit_log"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table


@pytest.mark.inv("INV-ARCH-05", "INV-TEN-03")
def test_no_context_insert_rejected(db: Database, tenant_a: SeedTenant) -> None:
    with db.connect("hk_app") as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute(
            "INSERT INTO core.company (tenant_id, code, name) VALUES (%s, 'no-context', 'بی زمینه')", (tenant_a.id,)
        )
