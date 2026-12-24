"""نمایهٔ جست‌وجوی فیلد سفارشی همیشه تصویر دقیق ردیف‌هاست (INV-CF-03، INV-SET-05 بند دوم)."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from time import sleep
from typing import Any
from uuid import UUID

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from tests.support.concurrency import failures, race
from tests.support.custom_fields import (
    add_field,
    add_party,
    documents,
    field_def,
    index_rows,
    projection,
    scoped,
    set_custom,
)
from tests.support.database import Database
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work

pytestmark = pytest.mark.db
SHARED = settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
SAMPLES: dict[str, list[Any]] = {
    "text": ["علي رضايي", "Tehran", "۱۲۳", "x" * 200, None],
    "int": [0, -7, 10**17, None],
    "decimal": ["0", "12.500000", "-3.1", None],
    "bool": [True, False, None],
    "date": ["2026-03-21", "2028-02-29", None],
    "enum": ["a", "b", None],
    "multi_enum": [["a"], ["b", "c"], [], None],
    "ref": ["018f2b7c-1f2a-7000-8000-000000000001", None],
}
ACTION = st.one_of(
    st.tuples(st.just("write"), st.dictionaries(st.sampled_from(sorted(SAMPLES)), st.integers(0, 4), max_size=4)),
    st.tuples(
        st.just("change"), st.integers(0, 9), st.dictionaries(st.sampled_from(sorted(SAMPLES)), st.integers(0, 4))
    ),
    st.tuples(st.just("remove"), st.integers(0, 9)),
    st.tuples(st.just("toggle"), st.sampled_from(sorted(SAMPLES))),
    st.tuples(st.just("rebuild")),
)


def _document(picks: dict[str, int]) -> dict[str, Any]:
    return {kind: SAMPLES[kind][n % len(SAMPLES[kind])] for kind, n in picks.items()}


@pytest.mark.inv("INV-CF-03", "INV-SET-05")
@given(actions=st.lists(ACTION, min_size=1, max_size=15), indexed=st.sets(st.sampled_from(sorted(SAMPLES))))
@SHARED
def test_custom_field_index_projection_property(
    db: Database, tenant_a: SeedTenant, actions: list[tuple[Any, ...]], indexed: set[str]
) -> None:
    """پس از هر نوشتن، ویرایش، حذف، روشن و خاموش کردن نمایه، و بازسازی، نمایه همان است که از ردیف‌ها درمی‌آید."""
    fields = {kind: field_def(kind, kind, is_indexed=kind in indexed) for kind in SAMPLES}
    with scoped(db, tenant_a.id) as conn:
        for field in fields.values():
            add_field(conn, tenant_a.id, field)
        parties: list[UUID] = []
        for action, *details in actions:
            match action:
                case "write":
                    parties.append(add_party(conn, tenant_a, _document(details[0])))
                case "change" if parties:
                    set_custom(conn, parties[details[0] % len(parties)], _document(details[1]))
                case "remove" if parties:
                    conn.execute("DELETE FROM parties.party WHERE id = %s", (parties.pop(details[0] % len(parties)),))
                case "toggle":
                    fields[details[0]] = field_def(
                        details[0], details[0], id=fields[details[0]].id, is_indexed=not fields[details[0]].is_indexed
                    )
                    conn.execute(
                        "UPDATE core.custom_field_def SET is_indexed = NOT is_indexed WHERE id = %s",
                        (fields[details[0]].id,),
                    )
                case "rebuild":
                    row = conn.execute("SELECT core.custom_field_reindex('parties.party') AS n").fetchone()
                    assert row == {"n": len(index_rows(conn, tenant_a.id))}
                case _:
                    continue
            assert index_rows(conn, tenant_a.id) == projection(conn, tenant_a.id, list(fields.values())), action
        conn.rollback()


@pytest.fixture
def two_tenants(db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant) -> list[SeedTenant]:
    return [tenant_a, tenant_b]


@pytest.mark.inv("INV-CF-03")
def test_a_rebuild_touches_only_the_current_tenant(db: Database, two_tenants: list[SeedTenant]) -> None:
    fields = [field_def("size", "text", is_indexed=True) for _ in two_tenants]
    for tenant, field in zip(two_tenants, fields, strict=True):
        with scoped(db, tenant.id) as conn:
            add_field(conn, tenant.id, field)
            add_party(conn, tenant, {"size": tenant.ref.slug})
            conn.execute("SET LOCAL session_replication_role = replica")
            conn.execute("DELETE FROM core.custom_field_index WHERE tenant_id = %s", (tenant.id,))  # نمایهٔ گم‌شده
    first, second = two_tenants
    with db.connect() as conn:  # hk_app
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(first.id),))
        assert conn.execute("SELECT core.custom_field_reindex('parties.party')").fetchone() == (1,)
    with scoped(db, first.id) as conn:
        assert index_rows(conn, first.id) == projection(conn, first.id, fields[:1])
        assert index_rows(conn, second.id) == []
    with db.connect() as conn, pytest.raises(psycopg.errors.RaiseException, match="HK_TENANT_CONTEXT_MISSING"):
        conn.execute("SELECT core.custom_field_reindex('parties.party')")


@pytest.mark.inv("INV-CF-03", "INV-SET-05")
@pytest.mark.parametrize("turn_on", [True, False])
async def test_a_row_written_while_the_index_is_switched_is_not_lost(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, turn_on: bool
) -> None:
    """نویسنده تعریف قدیمی را خوانده و هنوز commit نکرده؛ بی قفل، ردیفش در بازسازی دیده نمی‌شد و جا می‌ماند."""
    field = field_def("size", "text", is_indexed=not turn_on)
    with scoped(db, tenant_a.id) as conn:
        add_field(conn, tenant_a.id, field)
    insert = text(
        "INSERT INTO parties.party (tenant_id, code, person_type, name, custom)"
        " VALUES (:tenant, :code, 'natural', 'مشتری', jsonb_build_object('size', CAST(:code AS text)))"
    )
    switch = text("UPDATE core.custom_field_def SET is_indexed = :on WHERE id = :id")

    async def act(index: int) -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            if index == 3:
                await asyncio.sleep(0.05)
                await uow.session.execute(switch, {"on": turn_on, "id": field.id})
                return
            await asyncio.sleep(0.01 * index)
            await uow.session.execute(insert, {"tenant": tenant_a.id, "code": f"P{index}"})
            await asyncio.sleep(0.1)

    assert failures(await race(8, act)) == []
    after = field_def("size", "text", id=field.id, is_indexed=turn_on)
    with scoped(db, tenant_a.id) as conn:
        assert len(documents(conn, tenant_a.id)) == 7
        assert index_rows(conn, tenant_a.id) == projection(conn, tenant_a.id, [after])
        assert len(index_rows(conn, tenant_a.id)) == (7 if turn_on else 0)


@pytest.mark.inv("INV-CF-03", "INV-SET-05")
@pytest.mark.parametrize("act", ["edit", "remove"])
def test_a_row_changed_just_before_the_index_is_switched_on_leaves_no_old_row(
    db: Database, tenant_a: SeedTenant, act: str
) -> None:
    """ویرایش یا حذف commit نشده، سپس روشن شدن نمایه که هنوز ردیف پیشین را می‌بیند.

    اگر حذف از نمایه پیش از قفل باشد، ردیفی را که بازسازی هم‌زمان ساخته نمی‌بیند: مقدار کهنه یا ردیف یتیم می‌ماند.
    """
    field = field_def("size", "text", is_indexed=False)
    with scoped(db, tenant_a.id) as conn:
        add_field(conn, tenant_a.id, field)
        party = add_party(conn, tenant_a, {"size": "قدیمی"})
    switch = "UPDATE core.custom_field_def SET is_indexed = true WHERE id = %s"
    with scoped(db, tenant_a.id) as editor, scoped(db, tenant_a.id) as manager:
        # نویسنده قفل ردیف را دارد ولی هنوز به تریگر نمایه نرسیده است
        editor.execute("SELECT 1 FROM parties.party WHERE id = %s FOR UPDATE", (party,))
        manager.execute(switch, (field.id,))
        with ThreadPoolExecutor(1) as pool:
            writing = pool.submit(_change if act == "edit" else _remove, editor, party)
            _until_blocked(db, editor.info.backend_pid)
            manager.commit()
            writing.result(timeout=30)
        editor.commit()
    after = field_def("size", "text", id=field.id, is_indexed=True)
    with scoped(db, tenant_a.id) as conn:
        found = index_rows(conn, tenant_a.id)
        assert found == projection(conn, tenant_a.id, [after])
        assert [row[2] for row in found] == (["تازه"] if act == "edit" else [])


@pytest.mark.inv("INV-CF-03")
def test_an_editor_waits_for_the_switch_without_holding_index_rows(db: Database, tenant_a: SeedTenant) -> None:
    """خاموش کردن نمایه ردیف‌های نمایه را پاک می‌کند؛ ویرایشگری که پیش از قفل آن‌ها را گرفته باشد بن‌بست می‌سازد."""
    field = field_def("size", "text", is_indexed=True)
    with scoped(db, tenant_a.id) as conn:
        add_field(conn, tenant_a.id, field)
        parties = [add_party(conn, tenant_a, {"size": f"n{n}"}) for n in range(6)]
    with scoped(db, tenant_a.id) as manager, ThreadPoolExecutor(len(parties)) as pool:
        editors = [scoped(db, tenant_a.id) for _ in parties]
        try:
            manager.execute("SELECT 1 FROM core.custom_field_def WHERE id = %s FOR UPDATE", (field.id,))
            manager.execute(
                "SELECT pg_advisory_xact_lock(1128679768, core.custom_field_lock_key(%s, 'parties.party'))",
                (tenant_a.id,),
            )
            writing = [pool.submit(_change, e, p) for e, p in zip(editors, parties, strict=True)]
            for editor in editors:
                _until_blocked(db, editor.info.backend_pid)
            manager.execute("SET LOCAL lock_timeout = '2s'")
            manager.execute("UPDATE core.custom_field_def SET is_indexed = false WHERE id = %s", (field.id,))
            manager.commit()
            for done, editor in zip(writing, editors, strict=True):
                done.result(timeout=30)
                editor.commit()
        finally:
            for editor in editors:
                editor.close()
    with scoped(db, tenant_a.id) as conn:
        assert index_rows(conn, tenant_a.id) == []


def _change(conn: psycopg.Connection[Any], party: UUID) -> None:
    set_custom(conn, party, {"size": "تازه"})


def _remove(conn: psycopg.Connection[Any], party: UUID) -> None:
    conn.execute("DELETE FROM parties.party WHERE id = %s", (party,))


def _until_blocked(db: Database, pid: int) -> None:
    """تا وقتی این اتصال پشت قفل دیگری بایستد."""
    with db.admin() as conn:
        for _ in range(500):
            [(blocked,)] = conn.execute("SELECT cardinality(pg_blocking_pids(%s)) > 0", (pid,)).fetchall()
            if blocked:
                return
            sleep(0.01)
    raise AssertionError("the connection never waited for a lock")
