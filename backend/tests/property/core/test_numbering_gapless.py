"""شماره‌گذاری بی‌فاصله با اتصال‌های واقعی (INV-NUM-01): در ایران شمارهٔ سند و فاکتور نباید کسری یا تکرار داشته باشد.

هر آزمون تراکنش‌های واقعی هم‌زمان دارد: برگشت، savepoint، کشته شدن اتصال، و مرز سال در نیمه‌شب نوروز تهران.
"""

from __future__ import annotations

import asyncio
import random  # noqa: TID251 — ترتیب تکرارپذیر آزمون، نه راز
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlalchemy import text
from tests.support.clock import FrozenClock
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.numbering import INVOICE, JalaliFiscalYears, counters, ensure, issued, series_spec
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.core.api.numbering import AllocatedNumber, NumberingService, ResetPolicy
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, configure_db_router, unit_of_work
from hesabketab.kernel.ports import fiscal_year_lookup
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time import business_date

pytestmark = pytest.mark.db
SHARED = settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
WRITERS = 20
NUMBERS = NumberingService()


class Refused(Exception):  # noqa: N818
    """فرمان پس از گرفتن شماره شکست می‌خورد."""


@pytest.fixture
async def twenty_connections(app_settings: Settings) -> AsyncIterator[DbRouter]:
    """هر نویسنده اتصال خودش را دارد؛ استخر پیش‌فرض ده‌تایی نصف آن‌ها را پشت هم می‌گذاشت."""
    assert app_settings.db is not None
    wide = app_settings.model_copy(update={"db": app_settings.db.model_copy(update={"pool_size": WRITERS + 2})})
    router = DbRouter(wide)
    previous = configure_db_router(router)
    try:
        yield router
    finally:
        configure_db_router(previous)
        await router.dispose()


@pytest.fixture
def years() -> Iterator[JalaliFiscalYears]:
    fake = JalaliFiscalYears()
    fiscal_year_lookup.clear()
    fiscal_year_lookup.bind(fake)
    yield fake
    fiscal_year_lookup.clear()


async def take(uow: UnitOfWork, tenant: SeedTenant, moment: datetime) -> AllocatedNumber:
    return await NUMBERS.allocate(
        uow,
        company_id=tenant.company_id,
        doc_type=INVOICE,
        doc_id=uuid4(),
        doc_date=business_date(FrozenClock(moment)),
    )


def assert_gapless(db: Database, series_id: UUID, committed: list[AllocatedNumber], start: int = 1) -> None:
    """هر دوره دقیقاً {start..next-1} دارد و دقیقاً همان‌هایی که فرمان موفقشان برگردانده است."""
    ledger = issued(db, series_id)
    assert Counter((r["period_key"], r["value"], r["formatted"]) for r in ledger) == Counter(
        (n.period_key, n.value, n.formatted) for n in committed
    )
    following = counters(db, series_id)
    for period in {n.period_key for n in committed}:
        values = [r["value"] for r in ledger if r["period_key"] == period]
        assert values == list(range(start, following[period]))
    assert {r["status"] for r in ledger} <= {"used"}
    for period in following:
        assert rows(db, "SELECT * FROM core.number_gap_ranges(%s, %s)", series_id, period) == []


@pytest.mark.inv("INV-NUM-01")
async def test_inv_num_01_gapless_under_concurrency(
    db: Database, twenty_connections: DbRouter, tenant_a: SeedTenant
) -> None:
    """۲۰ اتصال، هرکدام ۲۰ سند، یک‌سوم آن‌ها پس از گرفتن شماره برمی‌گردند."""
    series_id = await ensure(tenant_a, series_spec(tenant_a, start_value=101))
    moment = datetime(2026, 11, 22, 8, 30, tzinfo=UTC)
    committed: list[AllocatedNumber] = []
    connections: set[int] = set()
    refused = 0

    async def writer(index: int) -> None:
        nonlocal refused
        rng = random.Random(index)  # noqa: S311
        for _ in range(20):
            fails = rng.random() < 1 / 3
            try:
                async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
                    number = await take(uow, tenant_a, moment)
                    connections.add((await uow.session.execute(text("SELECT pg_backend_pid()"))).scalar_one())
                    if fails:
                        raise Refused
                committed.append(number)
            except Refused:
                refused += 1

    assert failures(await race(WRITERS, writer)) == []
    assert refused > 50
    assert len(connections) == WRITERS  # واقعاً بیست اتصال
    assert len(committed) == 400 - refused
    assert_gapless(db, series_id, committed, start=101)


@pytest.mark.inv("INV-NUM-01")
async def test_a_killed_backend_leaves_no_gap(db: Database, twenty_connections: DbRouter, tenant_a: SeedTenant) -> None:
    """برق سرور می‌رود: اتصال‌هایی که شماره گرفته‌اند و هنوز commit نکرده‌اند کشته می‌شوند."""
    series_id = await ensure(tenant_a, series_spec(tenant_a))
    moment = datetime(2026, 11, 22, 8, 30, tzinfo=UTC)
    committed: list[AllocatedNumber] = []

    async def writer(index: int) -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            number = await take(uow, tenant_a, moment)
            if index % 4 == 0:
                await uow.session.execute(text("SELECT pg_terminate_backend(pg_backend_pid())"))
        committed.append(number)

    broken = failures(await race(WRITERS, writer))
    assert (len(broken), len(committed)) == (5, 15)
    assert_gapless(db, series_id, committed)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        following = await take(uow, tenant_a, moment)
    assert following.value == 16
    assert_gapless(db, series_id, [*committed, following])


@pytest.mark.inv("INV-NUM-01")
async def test_a_backend_killed_from_outside_releases_the_counter(
    db: Database, twenty_connections: DbRouter, tenant_a: SeedTenant
) -> None:
    """یکی شماره را گرفته و مانده است؛ دیگری پشت قفل شمارنده منتظر است. کشتن اولی همان شماره را به دومی می‌دهد."""
    series_id = await ensure(tenant_a, series_spec(tenant_a))
    moment = datetime(2026, 11, 22, 8, 30, tzinfo=UTC)
    holding, pid = asyncio.Event(), 0

    async def holder() -> None:
        nonlocal pid
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await take(uow, tenant_a, moment)
            pid = (await uow.session.execute(text("SELECT pg_backend_pid()"))).scalar_one()
            holding.set()
            await asyncio.sleep(0.5)
            await uow.session.execute(text("SELECT 1"))

    async def waiter() -> AllocatedNumber:
        await holding.wait()
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            return await take(uow, tenant_a, moment)

    async def killer() -> None:
        await holding.wait()
        blocked = "SELECT 1 FROM pg_stat_activity WHERE %s = ANY (pg_blocking_pids(pid))"
        while not rows(db, blocked, pid):  # noqa: ASYNC110 — پایگاه داده رویدادی به این حلقه نمی‌دهد
            await asyncio.sleep(0.01)
        rows(db, "SELECT pg_terminate_backend(%s)", pid)

    first, second, _ = await asyncio.gather(holder(), waiter(), killer(), return_exceptions=True)
    assert isinstance(first, Exception)
    assert isinstance(second, AllocatedNumber)
    assert second.value == 1
    assert_gapless(db, series_id, [second])


@pytest.mark.inv("INV-NUM-01")
@pytest.mark.parametrize(
    ("nowruz", "before", "after"),
    [
        (datetime(2026, 3, 20, 20, 30, tzinfo=UTC), "1404", "1405"),  # سال ۱۴۰۴ عادی، ۲۹ اسفند
        (datetime(2025, 3, 20, 20, 30, tzinfo=UTC), "1403", "1404"),  # سال ۱۴۰۳ کبیسه، ۳۰ اسفند
        (datetime(2021, 3, 20, 20, 30, tzinfo=UTC), "1399", "1400"),
    ],
)
@pytest.mark.parametrize("policy", [ResetPolicy.JALALI_YEAR, ResetPolicy.JALALI_MONTH, ResetPolicy.FISCAL_YEAR])
async def test_the_year_turns_at_midnight_in_tehran_while_everyone_is_selling(
    db: Database,
    twenty_connections: DbRouter,
    tenant_a: SeedTenant,
    years: JalaliFiscalYears,
    nowruz: datetime,
    before: str,
    after: str,
    policy: ResetPolicy,
) -> None:
    """نیمه‌شب تهران ۲۰:۳۰ UTC روز پیش است. فروشنده‌ها در دو سوی مرز هم‌زمان می‌فروشند و هر سال زنجیرهٔ خودش را دارد."""
    series_id = await ensure(tenant_a, series_spec(tenant_a, reset_policy=policy))
    committed: list[AllocatedNumber] = []

    async def writer(index: int) -> None:
        rng = random.Random(index)  # noqa: S311
        for step in range(6):
            offset = timedelta(microseconds=1) if step == 0 else timedelta(seconds=rng.randint(1, 3600))
            moment = nowruz - offset if (index + step) % 2 else nowruz + offset - timedelta(microseconds=1)
            try:
                async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
                    number = await take(uow, tenant_a, moment)
                    assert number.formatted.startswith(f"{before if moment < nowruz else after}-")
                    if rng.random() < 0.25:
                        raise Refused
                committed.append(number)
            except Refused:
                pass

    assert failures(await race(WRITERS, writer)) == []
    expected = {
        ResetPolicy.JALALI_YEAR: {f"jy:{before}", f"jy:{after}"},
        ResetPolicy.JALALI_MONTH: {f"jm:{before}-12", f"jm:{after}-01"},
        ResetPolicy.FISCAL_YEAR: {years.key(tenant_a.company_id, int(y)) for y in (before, after)},
    }[policy]
    assert {n.period_key for n in committed} == expected
    assert_gapless(db, series_id, committed)


STEP = st.tuples(
    st.sampled_from(["commit", "rollback", "savepoint"]),
    st.integers(1, 3),
    st.sampled_from([datetime(2026, 3, 20, 20, 29, 59, 999999, tzinfo=UTC), datetime(2026, 3, 20, 20, 30, tzinfo=UTC)]),
)


@pytest.mark.inv("INV-NUM-01")
@given(plans=st.lists(st.lists(STEP, min_size=1, max_size=4), min_size=2, max_size=6))
@SHARED
async def test_property_any_interleaving_is_gapless(
    db: Database, twenty_connections: DbRouter, tenant_a: SeedTenant, plans: list[list[tuple[str, int, datetime]]]
) -> None:
    """چند سند در یک تراکنش، برگشت کامل و برگشت تا savepoint، در هر ترتیب هم‌زمانی."""
    spec = series_spec(tenant_a, code=f"s{uuid4().hex[:12]}", doc_type=f"test.d{uuid4().hex[:12]}")
    series_id = await ensure(tenant_a, spec)
    committed: list[AllocatedNumber] = []

    async def writer(index: int) -> None:
        for outcome, size, moment in plans[index]:
            kept: list[AllocatedNumber] = []
            try:
                async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:

                    async def one(uow: UnitOfWork = uow, moment: datetime = moment) -> AllocatedNumber:
                        return await NUMBERS.allocate(
                            uow, company_id=tenant_a.company_id, doc_type=spec.doc_type, doc_id=uuid4(),
                            doc_date=business_date(FrozenClock(moment)),
                        )  # fmt: skip

                    kept += [await one() for _ in range(size)]
                    if outcome == "savepoint":
                        try:
                            async with uow.savepoint():
                                await one()
                                raise Refused
                        except Refused:
                            pass
                        kept.append(await one())
                    if outcome == "rollback":
                        raise Refused
                committed.extend(kept)
            except Refused:
                pass

    # هر تراکنش فقط یک دوره دارد، پس قفل دو شمارنده هیچ‌وقت برعکس گرفته نمی‌شود
    assert failures(await race(len(plans), writer)) == []
    assert_gapless(db, series_id, committed)
