"""هیچ راهی جز توابع شماره‌گذاری نیست (INV-NUM-07، INV-NUM-08): نقش برنامه، مستأجر دیگر و نبود زمینه."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import errors
from tests.support.database import Database
from tests.support.numbering import INVOICE, add_device, device_spec, ensure, issued, series_spec
from tests.support.tenants import SeedTenant

from hesabketab.core.api.numbering import Allocation
from hesabketab.kernel.db.engine import DbRouter

pytestmark = pytest.mark.db
KEY = "jy:1405"


@contextmanager
def app(db: Database, tenant: SeedTenant | None) -> Iterator[psycopg.Connection[Any]]:
    with db.connect("hk_app") as conn:
        if tenant is not None:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant.id),))
        yield conn


@pytest.mark.inv("INV-NUM-07")
async def test_the_application_role_never_writes_the_ledger_itself(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    series = await ensure(tenant_a, series_spec(tenant_a))
    with app(db, tenant_a) as conn:
        conn.execute("SELECT core.number_next(%s, %s, 'A-{seq}', %s, %s)", (series, KEY, INVOICE, uuid4()))
    statements = [
        "INSERT INTO core.number_counter (tenant_id, series_id, period_key, next_value) VALUES (core.current_tenant_id(), gen_random_uuid(), 'all', 1)",  # noqa: E501
        "UPDATE core.number_counter SET next_value = 100",
        "DELETE FROM core.number_counter",
        "INSERT INTO core.number_issued (tenant_id, series_id, period_key, value, formatted, status) VALUES (core.current_tenant_id(), gen_random_uuid(), 'all', 1, 'x', 'used')",  # noqa: E501
        "UPDATE core.number_issued SET formatted = 'x'",
        "DELETE FROM core.number_issued",
        "INSERT INTO core.number_reservation (tenant_id, series_id, period_key, device_id, range_start, range_end) VALUES (core.current_tenant_id(), gen_random_uuid(), 'all', gen_random_uuid(), 1, 2)",  # noqa: E501
        "UPDATE core.number_reservation SET status = 'closed'",
        "DELETE FROM core.number_reservation",
        "DELETE FROM core.number_series",
    ]
    for statement in statements:
        with app(db, tenant_a) as conn, pytest.raises(errors.InsufficientPrivilege):
            conn.execute(statement)
    assert [r["value"] for r in issued(db, series)] == [1]


CALLS = {
    "next": (
        "SELECT * FROM core.number_next(%(series)s, 'jy:1405', 'A-{seq}', 'test.sales_invoice', gen_random_uuid())"
    ),
    "reserve": "SELECT core.number_reserve_range(%(ranges)s, 'jy:1405', %(device)s, 5)",
    "record": (
        "SELECT core.number_record_external(%(till)s, 'jy:1405', 1, 'K1-1', 'test.sales_invoice', gen_random_uuid(),"
        " %(device)s)"
    ),
    "void": "SELECT core.number_void(%(till)s, 'jy:1405', 1, 'گم شده است')",
    "void_range": "SELECT core.number_void_range(%(till)s, 'jy:1405', 1, 2, 'گم شده است')",
    "close": "SELECT core.number_close_reservation(%(reservation)s, 'پایان شیفت')",
}


@pytest.mark.inv("INV-NUM-07", "INV-NUM-08")
async def test_every_function_checks_the_tenant_itself(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    """حتی اگر RLS روزی خاموش شود: تابع definer سری را با مستأجر زمینه می‌خواند."""
    device = add_device(db, tenant_a)
    ids: dict[str, UUID] = {
        "device": device,
        "series": await ensure(tenant_a, series_spec(tenant_a)),
        "ranges": await ensure(
            tenant_a,
            series_spec(tenant_a, code="r", pattern="R-{seq}", allocation=Allocation.RESERVED_RANGES, is_default=False),
        ),
        "till": await ensure(tenant_a, device_spec(tenant_a, device, pattern="{device}-{seq}")),
    }
    with app(db, tenant_a) as conn:
        found = conn.execute(
            "SELECT (core.number_reserve_range(%s, 'jy:1405', %s, 5)).id", (ids["ranges"], device)
        ).fetchone()
        assert found is not None
        ids["reservation"] = found[0]
    for tenant in (tenant_b, None):
        for name, call in CALLS.items():
            with app(db, tenant) as conn, pytest.raises(errors.RaiseException) as refused:
                conn.execute(call, ids)
            code = "HK_NUM_RESERVATION" if name == "close" else "HK_NUM_SERIES_NOT_FOUND"
            assert code in str(refused.value), (name, tenant)
    with db.admin() as conn:  # RLS برداشته؛ فقط شرط درون تابع مانده است
        for table in ("number_series", "number_counter", "number_reservation", "number_issued"):
            conn.execute(f"ALTER TABLE core.{table} NO FORCE ROW LEVEL SECURITY")
            conn.execute(f"ALTER TABLE core.{table} DISABLE ROW LEVEL SECURITY")
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_b.id),))
        conn.execute("SET LOCAL ROLE hk_app")
        for name, call in CALLS.items():
            with pytest.raises(errors.RaiseException) as refused, conn.transaction():
                conn.execute(call, ids)
            assert "HK_NUM_RESERVATION" in str(refused.value) or "HK_NUM_SERIES_NOT_FOUND" in str(refused.value), name
        conn.rollback()


@pytest.mark.inv("INV-NUM-07")
async def test_the_functions_refuse_every_shortcut(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    device = add_device(db, tenant_a)
    till = await ensure(tenant_a, device_spec(tenant_a, device, pattern="{device}-{seq}"))
    ranges = await ensure(
        tenant_a, series_spec(tenant_a, code="r", pattern="R-{seq}", allocation=Allocation.RESERVED_RANGES)
    )
    record = "SELECT core.number_record_external(%s, %s, %s, 'x', 'test.sales_invoice', gen_random_uuid(), %s, %s)"
    refused: list[tuple[str, tuple[Any, ...], str]] = [
        (record, (till, KEY, 1, None, None), "HK_NUM_DEVICE"),  # بی دستگاه
        (record, (till, KEY, 10_001, device, None), "HK_NUM_OUT_OF_WINDOW"),
        (record, (till, "jm:1405", 1, device, None), "HK_NUM_BAD_PERIOD"),
        (record, (till, "jm:1405-01", 1, device, None), "do not fit"),  # دورهٔ سیاست دیگر: سری در این میان عوض شده
        (record, (till, KEY, 0, device, None), "HK_NUM_OUT_OF_RANGE"),
        (record, (ranges, KEY, 1, device, None), "HK_NUM_NOT_IN_RESERVATION"),
    ]
    for call, params, code in refused:
        with app(db, tenant_a) as conn, pytest.raises(errors.DatabaseError, match=code):
            conn.execute(call, params)
    with app(db, tenant_a) as conn:
        row = conn.execute("SELECT (core.number_reserve_range(%s, %s, %s, 4)).id", (ranges, KEY, device)).fetchone()
        assert row is not None
    with app(db, tenant_a) as conn, pytest.raises(errors.RaiseException, match="HK_NUM_RESERVED"):
        conn.execute("SELECT core.number_void_range(%s, %s, 1, 2, 'گم شده است')", (ranges, KEY))
    with app(db, tenant_a) as conn:
        conn.execute("SELECT core.number_close_reservation(%s, 'پایان شیفت')", (row[0],))
    with app(db, tenant_a) as conn, pytest.raises(errors.RaiseException, match="HK_NUM_RESERVATION"):
        conn.execute("SELECT core.number_close_reservation(%s, 'پایان شیفت')", (row[0],))  # بستن نهایی است
    with app(db, tenant_a) as conn, pytest.raises(errors.RaiseException, match="HK_NUM_NOT_IN_RESERVATION"):
        conn.execute(record, (ranges, KEY, 1, device, row[0]))


@pytest.mark.inv("INV-NUM-07")
def test_other_runtime_roles_have_no_way_in(db: Database) -> None:
    functions = ("number_next(uuid,text,text,text,uuid)", "number_reserve_range(uuid,text,uuid,integer)")
    with db.admin() as conn:
        for role in ("hk_dispatcher", "public"):
            for function in functions:
                found = conn.execute(
                    "SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, f"core.{function}")
                ).fetchone()
                assert found == (False,), (role, function)
