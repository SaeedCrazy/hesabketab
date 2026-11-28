"""INV-ARCH-06 و R-07 (ADR 0001): context مستأجر و GUCهای `app.*`/`hk.*` هرگز بین تراکنش‌ها، کلاینت‌ها یا اتصال‌های
استخر نشت نمی‌کنند — از راه PgBouncer در حالت transaction، با prepared statement پروتکلی psycopg و engine ناهمگام
SQLAlchemy.

فقط وقتی اجرا می‌شود که `HK_TEST_PGBOUNCER_DSN` تنظیم شده باشد: DSN نقش `hk_app` به PgBouncer با
`pool_mode=transaction` و ورودی `*` در `[databases]` (نام پایگاه داده را آزمون عوض می‌کند). راه‌اندازی:
docs/runbooks/dev-setup.md.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections import defaultdict
from collections.abc import Iterator

import psycopg
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from psycopg.conninfo import make_conninfo
from sqlalchemy import text

from hesabketab.kernel.db.engine import async_engine

PGBOUNCER_DSN = os.environ.get("HK_TEST_PGBOUNCER_DSN", "")

pytestmark = [
    pytest.mark.db,
    pytest.mark.pgbouncer,
    pytest.mark.skipif(not PGBOUNCER_DSN, reason="HK_TEST_PGBOUNCER_DSN not set (PgBouncer transaction mode)"),
]

CLIENTS = 5
# شمار طرح‌های عمومی و سفارشی statementهای پارامتردار همین backend (بی خودِ این پرس‌وجو)
PLAN_COUNTS = (
    "SELECT coalesce(sum(generic_plans), 0), coalesce(sum(custom_plans), 0) FROM pg_prepared_statements"
    " WHERE cardinality(parameter_types) > 0 AND statement NOT LIKE '%pg_prepared_statements%'"
)
MODULES = ("core", "ledger", "pos")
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


@settings(max_examples=60, deadline=None)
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


def test_backends_really_are_shared(bouncer_clients: list[psycopg.Connection[tuple[object, ...]]]) -> None:
    """بدون اشتراک backend، آزمون نشت بی‌معنا بود: دست‌کم یک backend به بیش از یک کلاینت خدمت می‌دهد."""
    served: dict[object, set[int]] = defaultdict(set)
    for _ in range(4):
        for i, conn in enumerate(bouncer_clients):
            with conn.transaction():
                pid = conn.execute("SELECT pg_backend_pid()").fetchone()
            served[pid].add(i)
    assert any(len(clients) > 1 for clients in served.values()), dict(served)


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


COUNT_PERMISSIONS = text("SELECT count(*) FROM core.permission WHERE module = :m")
AFTER_COMMIT_PROBE = text("SELECT core.current_tenant_id()::text, current_setting('statement_timeout')")


async def _concurrent_uows(dsn: str, count: int) -> tuple[list[str], int]:
    engine = async_engine(dsn, prepare_threshold=5, pool_size=8, application_name="hk-test-context")
    leaks: list[str] = []

    async def uow(i: int) -> None:
        tenant = str(uuid.uuid4())
        async with engine.connect() as conn:
            async with conn.begin():
                await conn.execute(
                    text(
                        "SELECT set_config('app.tenant_id', :t, true), set_config('statement_timeout', '4321ms', true)"
                    ),
                    {"t": tenant},
                )
                for k in range(3):
                    await conn.execute(COUNT_PERMISSIONS, {"m": MODULES[k]})
                    await asyncio.sleep(0.001 * (i % 3))
                    seen = (await conn.execute(text("SELECT core.current_tenant_id()::text"))).scalar_one()
                    if seen != tenant:
                        leaks.append(f"uow {i} saw {seen}")
            async with conn.begin():
                row = (await conn.execute(AFTER_COMMIT_PROBE)).one()
                if row[0] is not None or row[1] == "4321ms":
                    leaks.append(f"uow {i} after commit saw {tuple(row)}")

    try:
        await asyncio.gather(*(uow(i) for i in range(count)))
    finally:
        await engine.dispose()
    return leaks, count


def test_sqlalchemy_async_engine_no_leak_under_concurrency(data_plane_db: tuple[str, str]) -> None:
    leaks, done = asyncio.run(_concurrent_uows(_bouncer_dsn(data_plane_db[0]), 120))
    assert done == 120
    assert leaks == []
