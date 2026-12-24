"""سری دستگاه آفلاین (INV-NUM-06، INV-NUM-08): پیشوند خودش، کسری دیدنی و ابطال فقط با دلیل."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.numbering import INVOICE, add_device, counters, device_spec, ensure, issued, series_spec
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.core.api.numbering import GapRow, NumberingService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

pytestmark = pytest.mark.db
NUMBERS = NumberingService()
KEY = "jy:1405"
_DAY = date(2026, 11, 22)


@pytest.fixture
def device(db: Database, tenant_a: SeedTenant) -> UUID:
    return add_device(db, tenant_a)


@pytest.fixture
async def series(db_router: DbRouter, tenant_a: SeedTenant, device: UUID) -> UUID:
    return await ensure(tenant_a, device_spec(tenant_a, device))


async def refused(awaitable: Any) -> ErrorCode:
    with pytest.raises(ProblemError) as caught:
        await awaitable
    return caught.value.code


async def record(tenant: SeedTenant, series_id: UUID, device_id: UUID, value: int, **values: Any) -> UUID:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        wanted: dict[str, Any] = {
            "series_id": series_id, "device_id": device_id, "period_key": KEY, "value": value,
            "formatted": f"K1-1405-{value}", "doc_type": INVOICE, "doc_id": uuid4(),
        }  # fmt: skip
        return await NUMBERS.record_device_number(uow, **(wanted | values))


async def void(tenant: SeedTenant, series_id: UUID, first: int, last: int, reason: str = "گم شده است") -> int:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        return await NUMBERS.void_range(uow, series_id=series_id, period_key=KEY, first=first, last=last, reason=reason)


async def gaps(tenant: SeedTenant, series_id: UUID) -> list[tuple[int, int]]:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.READ) as uow:
        found = await NUMBERS.gap_ranges(uow, series_id, KEY)
        assert await NUMBERS.gaps(uow, series_id, KEY) == [n for r in found for n in range(r.gap_start, r.gap_end + 1)]
    return [(r.gap_start, r.gap_end) for r in found]


@pytest.mark.inv("INV-NUM-06")
async def test_receipts_of_a_till_arrive_late_and_out_of_order(
    db: Database, tenant_a: SeedTenant, device: UUID, series: UUID
) -> None:
    for value in (5, 1, 2):
        await record(tenant_a, series, device, value)
    assert counters(db, series) == {KEY: 6}
    assert await gaps(tenant_a, series) == [(3, 4)]
    await record(tenant_a, series, device, 3)  # رسید جامانده همگام شد
    assert await gaps(tenant_a, series) == [(4, 4)]
    assert await void(tenant_a, series, 4, 4, "رسید  چاپ نشد") == 1
    assert await gaps(tenant_a, series) == []
    late = record(tenant_a, series, device, 4)  # شمارهٔ باطل‌شده دیگر مصرف نمی‌شود
    assert await refused(late) is ErrorCode.NUMBERING_ALREADY_ISSUED
    [voided] = [r for r in issued(db, series) if r["status"] == "voided"]
    assert (voided["value"], voided["void_reason"], voided["doc_id"]) == (4, "رسید چاپ نشد", None)
    [audited] = rows(
        db, "SELECT reason, details FROM core.audit_log WHERE resource_id = %s AND action = 'core.number.void'", series
    )
    assert audited["reason"] == "رسید چاپ نشد"
    assert '"range":[4,4]' in audited["details"]


@pytest.mark.inv("INV-NUM-06")
async def test_only_its_own_device_writes_in_a_device_series(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, device: UUID, series: UUID
) -> None:
    other = add_device(db, tenant_a, "صندوق دوم")
    assert await refused(record(tenant_a, series, other, 1)) is ErrorCode.NUMBERING_DEVICE_MISMATCH
    assert await refused(record(tenant_b, series, device, 1)) is ErrorCode.NUMBERING_SERIES_NOT_FOUND
    other_type = record(tenant_a, series, device, 1, doc_type="test.other")
    assert await refused(other_type) is ErrorCode.NUMBERING_ALLOCATION_MODE
    for formatted in ("K1-1405-2", "K2-1405-1", "K1-1404-1", "K1-1405-01"):
        late = record(tenant_a, series, device, 1, formatted=formatted)
        assert await refused(late) is ErrorCode.NUMBERING_FORMAT_MISMATCH
    server = await ensure(tenant_a, series_spec(tenant_a, code="server", pattern="K1-{jy}-{seq}"))
    assert await refused(record(tenant_a, server, device, 1)) is ErrorCode.NUMBERING_ALLOCATION_MODE
    assert issued(db, series) == issued(db, server) == []


@pytest.mark.inv("INV-NUM-06")
async def test_a_server_series_is_never_voided_and_a_void_needs_a_reason(
    db: Database, tenant_a: SeedTenant, device: UUID, series: UUID
) -> None:
    server = await ensure(tenant_a, series_spec(tenant_a, code="server", is_default=False, pattern="S-{seq}"))
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        await NUMBERS.allocate(
            uow, company_id=tenant_a.company_id, doc_type=INVOICE, doc_id=uuid4(), doc_date=_DAY, series_id=server
        )
    assert await refused(void(tenant_a, server, 1, 1)) is ErrorCode.NUMBERING_ALLOCATION_MODE
    await record(tenant_a, series, device, 3)
    assert await refused(void(tenant_a, series, 1, 1, "  کم ")) is ErrorCode.NUMBERING_VOID_REASON_REQUIRED
    assert await refused(void(tenant_a, series, 3, 3)) is ErrorCode.NUMBERING_ALREADY_ISSUED
    assert await refused(void(tenant_a, series, 1, 5)) is ErrorCode.NUMBERING_ALREADY_ISSUED
    assert await refused(void(tenant_a, series, 4, 9)) is ErrorCode.NUMBERING_OUT_OF_RANGE  # هنوز صادر نشده
    assert await gaps(tenant_a, series) == [(1, 2)]


@pytest.mark.inv("INV-NUM-06")
async def test_a_till_cannot_jump_far_ahead(db: Database, tenant_a: SeedTenant, device: UUID, series: UUID) -> None:
    """یک رسید با شمارهٔ ۹ میلیارد همهٔ شماره‌های میان را بی‌حساب می‌کرد؛ پنجره با تنظیم همان شعبه عوض می‌شود."""
    assert await refused(record(tenant_a, series, device, 10_001)) is ErrorCode.NUMBERING_OUT_OF_RANGE
    with db.admin() as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        conn.execute(
            "INSERT INTO core.setting_value (tenant_id, setting_key, level, company_id, branch_id, value)"
            " VALUES (%s, 'core.numbering.device_window', 'branch', %s, %s, '100')",
            (tenant_a.id, tenant_a.company_id, tenant_a.branch_id),
        )
    assert await refused(record(tenant_a, series, device, 101)) is ErrorCode.NUMBERING_OUT_OF_RANGE
    await record(tenant_a, series, device, 100)
    assert await gaps(tenant_a, series) == [(1, 99)]
    await record(tenant_a, series, device, 200)
    assert counters(db, series) == {KEY: 201}


@pytest.mark.inv("INV-NUM-08")
async def test_two_tills_never_share_a_pattern(db: Database, tenant_a: SeedTenant, device: UUID, series: UUID) -> None:
    second = add_device(db, tenant_a, "صندوق دوم")
    taken = ErrorCode.NUMBERING_PATTERN_TAKEN
    # همان الگو؛ و همان الگو با صفر پیش از عدد که از ۱۰۰۰ به بعد همان شماره‌ها را می‌سازد
    for pattern in ("{device}-{jy}-{seq}", "{device}-{jy}-{seq:4}", "K1-{jy}-{seq}"):
        spec = replace(device_spec(tenant_a, second, pattern=pattern), code="pos-second")
        assert await refused(ensure(tenant_a, spec)) is taken
    other = await ensure(tenant_a, device_spec(tenant_a, second, code="K2"))
    await record(tenant_a, series, device, 1)
    await record(tenant_a, other, second, 1, formatted="K2-1405-1")
    printed = [r["formatted"] for s in (series, other) for r in issued(db, s)]
    assert sorted(printed) == ["K1-1405-1", "K2-1405-1"]


@pytest.mark.inv("INV-NUM-08")
async def test_two_tills_enrolled_at_the_same_moment_get_two_patterns(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    devices = [add_device(db, tenant_a, f"صندوق {n}") for n in range(4)]

    async def enroll(index: int) -> UUID:
        padding = "{seq}" if index % 2 else "{seq:3}"
        spec = device_spec(tenant_a, devices[index], pattern="{device}-{jy}-" + padding)
        return await ensure(tenant_a, replace(spec, code=f"pos-{index}"))

    found = await race(4, enroll)
    assert sum(isinstance(f, UUID) for f in found) == 1
    assert {f.code for f in found if isinstance(f, ProblemError)} == {ErrorCode.NUMBERING_PATTERN_TAKEN}


@pytest.mark.inv("INV-NUM-06")
async def test_the_same_receipt_twice_at_once_is_recorded_once(
    db: Database, tenant_a: SeedTenant, device: UUID, series: UUID
) -> None:
    document = uuid4()
    found = await race(5, lambda _: record(tenant_a, series, device, 1, doc_id=document))
    assert sum(isinstance(f, UUID) for f in found) == 1
    assert {f.code for f in found if isinstance(f, ProblemError)} == {ErrorCode.NUMBERING_ALREADY_ISSUED}
    assert len(issued(db, series)) == 1


async def test_a_big_gap_stays_one_row(db: Database, tenant_a: SeedTenant, device: UUID, series: UUID) -> None:
    await record(tenant_a, series, device, 9_999)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        assert await NUMBERS.gap_ranges(uow, series, KEY) == [GapRow(1, 9_998)]
