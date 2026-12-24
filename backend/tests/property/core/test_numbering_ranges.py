"""هر ترتیب از تخصیص، رزرو، ثبت دستگاه، بستن و ابطال (INV-NUM-05): هیچ عددی دوبار، هیچ عددی بی‌حساب."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.numbering import INVOICE, add_device, counters, ensure, issued, series_spec
from tests.support.problems import raises_problem
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.core.api.numbering import Allocation, NumberingService, Reservation
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

pytestmark = pytest.mark.db
SHARED = settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
NUMBERS = NumberingService()
KEY, REASON = "jy:1405", "پایان شیفت صندوق"


@dataclass(frozen=True)
class Step:
    kind: str
    pick: int
    size: int
    fails: bool


STEPS = st.lists(
    st.builds(
        Step,
        kind=st.sampled_from(["reserve", "record", "record", "record", "close", "void"]),
        pick=st.integers(0, 30),
        size=st.integers(1, 6),
        fails=st.booleans(),
    ),
    max_size=14,
)


class Refused(Exception):  # noqa: N818
    pass


@dataclass
class Model:
    """آن‌چه فرمان‌های موفق باید در پایگاه داده گذاشته باشند."""

    tenant: SeedTenant
    series_id: UUID
    doc_type: str
    devices: list[UUID]
    active: list[Reservation] = field(default_factory=list)
    ranges: list[tuple[int, int]] = field(default_factory=list)
    used: set[int] = field(default_factory=set)
    voided: set[int] = field(default_factory=set)

    @asynccontextmanager
    async def command(self, *, fails: bool) -> AsyncIterator[UnitOfWork]:
        """یک تراکنش که گاهی پس از کار شماره‌گذاری شکست می‌خورد."""
        async with unit_of_work(ctx_for(self.tenant.owner), TxMode.WRITE) as uow:
            yield uow
            if fails:
                raise Refused

    async def apply(self, step: Step) -> None:
        if step.kind == "reserve":
            await self.reserve(step)
        elif self.active:
            chosen = self.active[step.pick % len(self.active)]
            await {"record": self.record, "close": self.close, "void": self.void}[step.kind](step, chosen)

    async def reserve(self, step: Step) -> None:
        async with self.command(fails=step.fails) as uow:
            made = await NUMBERS.reserve_range(
                uow, series_id=self.series_id, device_id=self.devices[step.pick % 2], period_key=KEY, size=step.size
            )
        self.active.append(made)
        self.ranges.append((made.range_start, made.range_end))

    async def record(self, step: Step, chosen: Reservation) -> None:
        size = chosen.range_end - chosen.range_start + 1
        value = chosen.range_start + step.pick % (size + 1)  # گاهی یکی بیرون از بازه
        refused = None
        async with self.command(fails=step.fails) as uow:
            try:
                async with uow.savepoint():
                    await NUMBERS.record_device_number(
                        uow,
                        series_id=self.series_id,
                        period_key=KEY,
                        value=value,
                        formatted=f"R-{value}",
                        doc_type=self.doc_type,
                        doc_id=uuid4(),
                        device_id=chosen.device_id,
                        reservation_id=chosen.id,
                    )
            except ProblemError as exc:
                refused = exc.code
        if value > chosen.range_end:
            assert refused is ErrorCode.NUMBERING_RESERVATION_INVALID
        elif value in self.used:
            assert refused is ErrorCode.NUMBERING_ALREADY_ISSUED
        else:
            assert refused is None
            self.used.add(value)

    async def close(self, step: Step, chosen: Reservation) -> None:
        unused = set(range(chosen.range_start, chosen.range_end + 1)) - self.used
        async with self.command(fails=step.fails) as uow:
            assert await NUMBERS.close_reservation(uow, chosen.id, REASON) == len(unused)
        self.active.remove(chosen)
        self.voided |= unused

    async def void(self, step: Step, chosen: Reservation) -> None:
        """عدد درون رزرو فعال فقط با بستن آن باطل می‌شود."""
        async with self.command(fails=step.fails) as uow:
            with raises_problem(ErrorCode.NUMBERING_RESERVATION_INVALID):
                async with uow.savepoint():
                    await NUMBERS.void(
                        uow, series_id=self.series_id, period_key=KEY, value=chosen.range_start, reason=REASON
                    )


@pytest.mark.inv("INV-NUM-05")
@given(steps=STEPS)
@SHARED
async def test_numbering_ops_property(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, steps: list[Step]
) -> None:
    devices = [add_device(db, tenant_a, f"صندوق {n}") for n in range(2)]
    mark, ranges = uuid4().hex[:12], Allocation.RESERVED_RANGES
    spec = series_spec(tenant_a, code=f"r{mark}", doc_type=f"test.d{mark}", pattern="R-{seq}", allocation=ranges)
    model = Model(tenant_a, await ensure(tenant_a, spec), spec.doc_type, devices)

    for step in steps:
        with suppress(Refused):
            await model.apply(step)

    following = counters(db, model.series_id).get(KEY, 1)
    allocated = [n for first, last in model.ranges for n in range(first, last + 1)]
    assert allocated == list(range(1, following))  # پیوسته و بی هم‌پوشانی
    gaps = "SELECT * FROM core.number_gaps(%s, %s)"
    assert rows(db, gaps, model.series_id, KEY) == []  # عدد رزرو فعال کسری نیست
    for reservation in list(model.active):
        await model.close(Step("close", 0, 1, fails=False), reservation)
    assert rows(db, gaps, model.series_id, KEY) == []
    ledger = issued(db, model.series_id, KEY)
    assert {r["value"] for r in ledger if r["status"] == "used"} == model.used
    assert {r["value"] for r in ledger if r["status"] == "voided"} == model.voided
    assert len(ledger) == following - 1 == len(model.used | model.voided)
    assert {r["void_reason"] for r in ledger if r["status"] == "voided"} <= {REASON}


@pytest.mark.inv("INV-NUM-05")
async def test_concurrent_reservations_never_overlap(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    device = add_device(db, tenant_a)
    series_id = await ensure(
        tenant_a, series_spec(tenant_a, pattern="R-{seq}", allocation=Allocation.RESERVED_RANGES, start_value=5)
    )
    sizes = [1, 7, 100, 3, 50, 2, 9, 1]

    async def reserve(index: int) -> tuple[int, int]:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            made = await NUMBERS.reserve_range(
                uow, series_id=series_id, device_id=device, period_key=KEY, size=sizes[index]
            )
            return made.range_start, made.range_end

    found = await race(len(sizes), reserve)
    assert failures(found) == []
    ranges = sorted(r for r in found if not isinstance(r, Exception))
    assert [n for first, last in ranges for n in range(first, last + 1)] == list(range(5, 5 + sum(sizes)))


@pytest.mark.inv("INV-NUM-05")
async def test_a_late_receipt_and_the_closing_of_its_range_race(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """صندوق هنگام بستن رزرو همان عدد را همگام می‌کند: یا «مصرف‌شده» می‌ماند یا رد می‌شود؛ هرگز هر دو و هرگز هیچ‌کدام."""
    device = add_device(db, tenant_a)
    series_id = await ensure(tenant_a, series_spec(tenant_a, pattern="R-{seq}", allocation=Allocation.RESERVED_RANGES))
    outcomes: set[str] = set()
    for _ in range(12):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            made = await NUMBERS.reserve_range(uow, series_id=series_id, device_id=device, period_key=KEY, size=3)

        async def contend(index: int, made: Reservation = made) -> UUID | int:
            async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
                if index == 0:
                    return await NUMBERS.close_reservation(uow, made.id, "پایان شیفت")
                return await NUMBERS.record_device_number(
                    uow, series_id=series_id, period_key=KEY, value=made.range_start, formatted=f"R-{made.range_start}",
                    doc_type=INVOICE, doc_id=uuid4(), device_id=device, reservation_id=made.id,
                )  # fmt: skip

        closed, recorded = await race(2, contend)
        assert not isinstance(closed, Exception)
        [row] = [r for r in issued(db, series_id, KEY) if r["value"] == made.range_start]
        if isinstance(recorded, Exception):
            assert isinstance(recorded, ProblemError)
            assert recorded.code is ErrorCode.NUMBERING_RESERVATION_INVALID
            assert (row["status"], closed) == ("voided", 3)
        else:
            assert (row["status"], closed) == ("used", 2)
        outcomes.add(row["status"])
    assert rows(db, "SELECT * FROM core.number_gaps(%s, %s)", series_id, KEY) == []
    assert outcomes  # هر ترتیبی پذیرفته است؛ درستی هر کدام بالا سنجیده شد
