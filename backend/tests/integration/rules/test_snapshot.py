"""snapshot محاسبه: تغییرناپذیر، بی تکرار و فقط از مقدارهای همان لحظه (INV-RUL-13، INV-RUL-19)."""

from __future__ import annotations

from datetime import date
from uuid import UUID

import psycopg
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.rules import Publisher, content, irr, rule
from tests.support.runtime import rows
from tests.support.settings import scoped
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab import __version__
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.rules.api.base import RulesService
from hesabketab.rules.api.evaluator import NotLoadedError, RuleScope, SnapshotRef

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-RUL-13")]
RULES = RulesService()
WAGE, HOURS = "payroll.wage.min_daily", "payroll.leave.hours_per_day"
FIRST, LAST = date(2026, 3, 21), date(2026, 4, 20)
YEARS = [
    rule(WAGE, irr("1000000"), effective_to="2026-04-10"),
    rule(WAGE, irr("1200000"), effective_from="2026-04-10", confidence="medium"),
]


@pytest.fixture
async def installed(publisher: Publisher, migrator: AsyncEngine) -> None:
    assert (await publisher.apply(migrator, content(values=[*YEARS, rule(HOURS, "7.33")]))).active


async def calculate(tenant: SeedTenant, *keys: str, first: date = FIRST, last: date = LAST) -> SnapshotRef:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        evaluator = await RULES.evaluator(uow)
        used = await evaluator.values(keys, first, last, scope=RuleScope(tenant.company_id))
        return await RULES.snapshot(
            uow, "payroll.run_calc", used, company_id=tenant.company_id, on_from=first, on_to=last
        )


async def test_a_snapshot_holds_every_value_of_the_period(
    installed: None, db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    ref = await calculate(tenant_a, WAGE, HOURS)
    assert (ref.engine_version, ref.min_confidence) == (__version__, "medium")
    [row] = rows(db, "SELECT * FROM rules.calc_snapshot")
    assert row["id"] == ref.snapshot_id
    assert row["content"][HOURS] == {"_": {"v": "7.33"}}
    ranges = row["content"][WAGE]["_"]["@ranges"]
    assert [(r["from"], r["value"]["amount"]) for r in ranges] == [("2024-03-20", "1000000"), ("2026-04-10", "1200000")]
    assert len(row["value_ids"]) == 3


async def test_equal_calculations_share_one_row(
    installed: None, db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    """حتی هم‌زمان؛ کسب‌وکار دیگر با همان مقدارها ردیف خودش را دارد."""
    found = await race(8, lambda _: calculate(tenant_a, WAGE))
    refs = {ref.snapshot_id for ref in found if isinstance(ref, SnapshotRef)}
    assert (len(found), len(refs)) == (8, 1), found
    other = await calculate(tenant_b, WAGE)
    assert other.snapshot_id not in refs
    assert (await calculate(tenant_a, HOURS)).snapshot_id not in refs
    assert len(rows(db, "SELECT 1 FROM rules.calc_snapshot")) == 3


async def test_a_package_activated_in_the_middle_stops_the_calculation(
    installed: None, db_router: DbRouter, tenant_a: SeedTenant, publisher: Publisher, migrator: AsyncEngine
) -> None:
    """محاسبه نسخهٔ پیشین را خوانده است: ثبت با مقدار کهنه رد می‌شود، نه بی‌صدا پذیرفته."""
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        evaluator = await RULES.evaluator(uow)
        old = await evaluator.value(HOURS, FIRST)
        changed = content(values=[*YEARS, rule(HOURS, "7")], seq=2)
        assert (await publisher.apply(migrator, changed)).active
        same = await evaluator.value(HOURS, LAST)
        assert same.value == old.value  # همین محاسبه دو نسخه نمی‌بیند
        fresh = await (await RULES.evaluator(uow)).value(HOURS, FIRST)
        assert fresh.value == {"v": "7"}
        with pytest.raises(ProblemError) as caught:
            async with uow.savepoint():
                await RULES.snapshot(uow, "payroll.run_calc", [old], company_id=None, on_from=FIRST, on_to=FIRST)
        assert caught.value.code is ErrorCode.RULES_SNAPSHOT_STALE


@pytest.mark.inv("INV-RUL-19")
async def test_nothing_is_calculated_past_the_coverage(
    db_router: DbRouter, tenant_a: SeedTenant, publisher: Publisher, migrator: AsyncEngine
) -> None:
    document = content(values=[rule(WAGE, irr("1000000"))], covers_to="2026-04-20")
    assert (await publisher.apply(migrator, document)).active
    assert (await calculate(tenant_a, WAGE, last=date(2026, 4, 19))).min_confidence == "high"
    with pytest.raises(ProblemError) as caught:
        await calculate(tenant_a, WAGE, last=date(2026, 4, 20))
    assert caught.value.code is ErrorCode.RULES_PACKAGE_STALE


async def test_a_gap_in_the_period_is_an_error(
    db_router: DbRouter, tenant_a: SeedTenant, publisher: Publisher, migrator: AsyncEngine
) -> None:
    values = [
        rule(WAGE, irr("1"), effective_to="2026-04-01"),
        rule(WAGE, irr("2"), effective_from="2026-04-02"),
    ]
    assert (await publisher.apply(migrator, content(values=values))).active
    with pytest.raises(ProblemError) as caught:
        await calculate(tenant_a, WAGE)
    assert caught.value.code is ErrorCode.RULES_PARAMETER_UNAVAILABLE
    await calculate(tenant_a, WAGE, last=date(2026, 3, 31))


def agreed_hours(db: Database, tenant: SeedTenant, since: str = "2026-03-21") -> UUID:
    """ساعت کار روزانهٔ یک شرکت به جای مقدار رسمی."""
    with scoped(db, tenant.id) as conn:
        row = conn.execute(
            "INSERT INTO rules.param_override (tenant_id, scope_level, company_id, key, effective_from, value,"
            " basis_kind, basis_ref, created_by, approved_by)"
            " VALUES (%s, 'company', %s, %s, %s, '{\"v\":\"8\"}', 'company_policy', 'آیین‌نامه', %s, %s) RETURNING id",
            (tenant.id, tenant.company_id, HOURS, since, tenant.owner.user_id, tenant.owner.user_id),
        ).fetchone()
    assert row is not None
    found: UUID = row["id"]
    return found


async def test_an_override_stands_on_the_official_values_behind_it(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, publisher: Publisher, migrator: AsyncEngine
) -> None:
    """مقدار رسمی میان دوره عوض شده و جایگزین هر دو را پوشانده است؛ محاسبه هیچ کلید دیگری ندارد. فراخوان فقط خروجی
    ارزیاب را می‌دهد و پایین‌ترین اطمینان مقدارهای پشت جایگزین در نتیجه می‌ماند."""
    hours = [
        rule(HOURS, "7.33", effective_to="2026-04-10"),
        rule(HOURS, "7", effective_from="2026-04-10", confidence="low"),
    ]
    assert (await publisher.apply(migrator, content(values=[*YEARS, *hours]))).active
    override_id = agreed_hours(db, tenant_a)
    ref = await calculate(tenant_a, HOURS)
    assert ref.min_confidence == "low"
    [saved] = rows(db, "SELECT * FROM rules.calc_snapshot")
    assert saved["override_ids"] == [override_id]
    assert [o["value"] for o in saved["content"]["@overrides"]] == [{"v": "8"}]
    ranges = saved["content"][HOURS]["_"]["@ranges"]
    assert [(r["from"], r["value"]) for r in ranges] == [("2024-03-20", {"v": "7.33"}), ("2026-04-10", {"v": "7"})]
    assert len(saved["value_ids"]) == 2
    await calculate(tenant_a, HOURS, WAGE)
    assert len(rows(db, "SELECT 1 FROM rules.calc_snapshot")) == 2


async def test_an_override_that_begins_inside_the_period(
    installed: None, db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """یک مقدار رسمی هم خودش به کار رفته و هم پشت جایگزین است؛ در snapshot یک بار می‌آید."""
    agreed_hours(db, tenant_a, "2026-04-05")
    await calculate(tenant_a, HOURS)
    [saved] = rows(db, "SELECT value_ids, content FROM rules.calc_snapshot")
    assert len(saved["value_ids"]) == 1
    assert (saved["content"][HOURS], len(saved["content"]["@overrides"])) == ({"_": {"v": "7.33"}}, 1)


async def test_a_calculation_without_any_official_value_is_refused(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, publisher: Publisher, migrator: AsyncEngine
) -> None:
    """قانون هنوز مقداری ندارد: جایگزین کار می‌کند، ولی بستهٔ مبنایی نیست که snapshot به آن تکیه کند."""
    assert (await publisher.apply(migrator, content(values=YEARS))).active
    agreed_hours(db, tenant_a)
    with pytest.raises(ProblemError) as caught:
        await calculate(tenant_a, HOURS)
    assert caught.value.code is ErrorCode.RULES_SNAPSHOT_STALE
    assert caught.value.params == {"reason": "no_official_value"}
    await calculate(tenant_a, HOURS, WAGE)


async def test_a_snapshot_never_changes(
    installed: None, db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    snapshot_id: UUID = (await calculate(tenant_a, WAGE)).snapshot_id
    for statement in (
        "UPDATE rules.calc_snapshot SET min_confidence = 'high' WHERE id = %s",
        "DELETE FROM rules.calc_snapshot WHERE id = %s",
    ):
        with scoped(db, tenant_a.id) as conn, pytest.raises(psycopg.Error, match="HK_IMMUTABLE"):
            conn.execute(statement, (snapshot_id,))


async def test_reading_what_was_not_preloaded_is_a_bug_not_a_guess(
    installed: None, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        evaluator = await RULES.evaluator(uow)
        await evaluator.preload([WAGE], FIRST, LAST)
        table = evaluator.table(RuleScope(tenant_a.company_id))
        assert table.value(WAGE, FIRST).value == irr("1000000")
        with pytest.raises(NotLoadedError):
            table.value(HOURS, FIRST)
        with pytest.raises(NotLoadedError):
            table.value(WAGE, date(2026, 5, 1))
