"""شمارهٔ صادرشده درون بازهٔ تخصیص‌یافته و شمارندهٔ یک‌سویه (INV-NUM-03)."""

from __future__ import annotations

from time import perf_counter
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from sqlalchemy import text
from tests.support.database import Database
from tests.support.numbering import INVOICE, add_device, counters, device_spec, ensure, issued, series_spec
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.core.api.numbering import MAX_RANGE, Allocation, NumberingService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

pytestmark = pytest.mark.db
NUMBERS = NumberingService()
KEY = "jy:1405"


@pytest.fixture
def device(db: Database, tenant_a: SeedTenant) -> UUID:
    return add_device(db, tenant_a)


@pytest.fixture
async def series(db_router: DbRouter, tenant_a: SeedTenant) -> UUID:
    return await ensure(tenant_a, series_spec(tenant_a, pattern="R-{seq}", allocation=Allocation.RESERVED_RANGES))


async def refused(awaitable: Any) -> ErrorCode:
    with pytest.raises(ProblemError) as caught:
        await awaitable
    return caught.value.code


async def reserve(tenant: SeedTenant, series_id: UUID, device_id: UUID, size: int, key: str = KEY) -> UUID:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        made = await NUMBERS.reserve_range(uow, series_id=series_id, device_id=device_id, period_key=key, size=size)
    return made.id


async def record(tenant: SeedTenant, series_id: UUID, value: int, **values: Any) -> UUID:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        wanted: dict[str, Any] = {
            "series_id": series_id, "period_key": KEY, "value": value, "formatted": f"R-{value}", "doc_type": INVOICE,
            "doc_id": uuid4(),
        }  # fmt: skip
        return await NUMBERS.record_device_number(uow, **(wanted | values))


@pytest.mark.inv("INV-NUM-03")
async def test_a_number_is_only_taken_from_the_range_of_its_device(
    db: Database, tenant_a: SeedTenant, series: UUID, device: UUID
) -> None:
    other = add_device(db, tenant_a, "صندوق دوم")
    mine, theirs = await reserve(tenant_a, series, device, 3), await reserve(tenant_a, series, other, 3)
    invalid = ErrorCode.NUMBERING_RESERVATION_INVALID
    await record(tenant_a, series, 3, device_id=device, reservation_id=mine)
    for value, device_id, reservation in (
        (4, device, mine),  # بیرون از بازه
        (4, device, theirs),  # بازهٔ دستگاه دیگر
        (1, other, mine),
        (1, device, None),
        (1, device, uuid4()),
    ):
        late = record(tenant_a, series, value, device_id=device_id, reservation_id=reservation)
        assert await refused(late) is invalid
    twice = record(tenant_a, series, 3, device_id=device, reservation_id=mine)
    assert await refused(twice) is ErrorCode.NUMBERING_ALREADY_ISSUED
    wrong_text = record(tenant_a, series, 1, device_id=device, reservation_id=mine, formatted="R-2")
    assert await refused(wrong_text) is ErrorCode.NUMBERING_FORMAT_MISMATCH
    assert [(r["value"], r["reservation_id"], r["device_id"]) for r in issued(db, series)] == [(3, mine, device)]


@pytest.mark.inv("INV-NUM-03")
async def test_the_rows_themselves_refuse_a_value_outside_the_allocated_range(
    db: Database, tenant_a: SeedTenant, series: UUID, device: UUID
) -> None:
    await reserve(tenant_a, series, device, 3)
    insert = (
        "INSERT INTO core.number_issued (tenant_id, series_id, period_key, value, formatted, status, doc_type, doc_id)"
        " VALUES (%s, %s, %s, %s, 'x', 'used', %s, %s)"
    )
    with db.admin() as conn, pytest.raises(psycopg.errors.RaiseException, match="HK_NUM_OUT_OF_RANGE"):
        conn.execute(insert, (tenant_a.id, series, KEY, 4, INVOICE, uuid4()))
    for statement, code in (
        ("UPDATE core.number_counter SET next_value = 2 WHERE series_id = %s", "HK_NUM_COUNTER"),
        ("UPDATE core.number_counter SET period_key = 'jy:1406' WHERE series_id = %s", "HK_NUM_COUNTER"),
        ("DELETE FROM core.number_counter WHERE series_id = %s", "HK_IMMUTABLE"),
        ("UPDATE core.number_reservation SET range_end = 9 WHERE series_id = %s", "HK_NUM_RESERVATION"),
    ):
        with db.admin() as conn, pytest.raises(psycopg.DatabaseError, match=code):
            conn.execute(statement, (series,))
    assert counters(db, series) == {KEY: 4}


@pytest.mark.inv("INV-NUM-03")
async def test_an_issued_number_never_changes(db: Database, tenant_a: SeedTenant, series: UUID, device: UUID) -> None:
    reservation = await reserve(tenant_a, series, device, 2)
    number = await record(tenant_a, series, 1, device_id=device, reservation_id=reservation)
    for statement in (
        "UPDATE core.number_issued SET formatted = 'دیگر' WHERE id = %s",
        "UPDATE core.number_issued SET status = 'voided', void_reason = 'پشیمان شدم', doc_id = NULL WHERE id = %s",
        "DELETE FROM core.number_issued WHERE id = %s",
    ):
        with db.admin() as conn, pytest.raises(psycopg.errors.RaiseException, match="HK_IMMUTABLE"):
            conn.execute(statement, (number,))


@pytest.mark.inv("INV-NUM-03", "INV-NUM-05")
async def test_a_reservation_needs_an_active_device_of_the_same_place(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, series: UUID, device: UUID
) -> None:
    mismatch = ErrorCode.NUMBERING_DEVICE_MISMATCH
    lost = add_device(db, tenant_a, "گم‌شده", status="lost")
    for wrong in (lost, add_device(db, tenant_b), uuid4()):
        assert await refused(reserve(tenant_a, series, wrong, 3)) is mismatch
    assert await refused(reserve(tenant_b, series, device, 3)) is ErrorCode.NUMBERING_SERIES_NOT_FOUND
    for size in (0, MAX_RANGE + 1):
        assert await refused(reserve(tenant_a, series, device, size)) is ErrorCode.NUMBERING_OUT_OF_RANGE
    for key in ("jm:1405-01", "all", "x"):
        assert await refused(reserve(tenant_a, series, device, 3, key)) is ErrorCode.VALIDATION_FAILED
    server = await ensure(tenant_a, series_spec(tenant_a, code="server", is_default=False))
    assert await refused(reserve(tenant_a, server, device, 3)) is ErrorCode.NUMBERING_ALLOCATION_MODE
    assert counters(db, series) == {}  # هیچ‌کدام شمارنده را جلو نبرد
    assert rows(db, "SELECT 1 FROM core.number_reservation WHERE series_id = %s", series) == []


@pytest.mark.serial
@pytest.mark.inv("INV-NUM-03")
async def test_the_biggest_range_closes_well_within_one_request(
    db: Database, tenant_a: SeedTenant, series: UUID, device: UUID
) -> None:
    """برای هر شمارهٔ مانده یک ردیف نوشته می‌شود؛ بازهٔ صدهزارتایی هیچ‌گاه در مهلت ۱۵ ثانیه بسته نمی‌شد."""
    reservation = await reserve(tenant_a, series, device, MAX_RANGE)
    started = perf_counter()
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        closed = await NUMBERS.close_reservation(uow, reservation, reason="پایان شیفت")
        limit = await uow.session.scalar(
            text("SELECT extract(epoch FROM current_setting('statement_timeout')::interval)")
        )
    assert closed == MAX_RANGE == len(issued(db, series))
    assert perf_counter() - started < float(limit) / 2


@pytest.mark.inv("INV-NUM-03")
async def test_a_void_is_not_longer_than_the_biggest_range(
    db_router: DbRouter, tenant_a: SeedTenant, device: UUID
) -> None:
    till = await ensure(tenant_a, device_spec(tenant_a, device))
    for first, last in ((1, MAX_RANGE + 1), (5, 4), (1, 10**15)):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            late = NUMBERS.void_range(uow, series_id=till, period_key=KEY, first=first, last=last, reason="گم شده است")
            assert await refused(late) is ErrorCode.NUMBERING_OUT_OF_RANGE
