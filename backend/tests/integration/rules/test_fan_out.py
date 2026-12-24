"""خبر فعال شدن بسته به هر کسب‌وکار زنده، یک بار و دسته‌ای (INV-RUL-17)."""

from __future__ import annotations

from uuid import UUID

import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.rules import Publisher, content, irr, ring_of, rule
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, provision, set_status

from hesabketab import registry
from hesabketab.contracts.events.rules import RulesPackageActivated
from hesabketab.kernel.context import TenantStatus
from hesabketab.kernel.security.signing import Refusal, UntrustedDocumentError

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-RUL-17")]
WAGE = "payroll.wage.min_daily"
DOCUMENT = content(values=[rule(WAGE, irr("1000000"))])


def told(db: Database) -> dict[UUID, int]:
    found = rows(
        db,
        "SELECT tenant_id, count(*) AS n FROM core.outbox_event"
        " WHERE event_type = 'rules.package.activated' GROUP BY 1",
    )
    return {row["tenant_id"]: row["n"] for row in found}


@pytest.fixture
def city(db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant) -> list[SeedTenant]:
    return [tenant_a, tenant_b, *(provision(db, f"city-{n}") for n in range(5))]


async def test_every_live_business_hears_once(
    db: Database, city: list[SeedTenant], publisher: Publisher, migrator: AsyncEngine
) -> None:
    left, resting = city[-1], city[-2]
    set_status(db, resting, TenantStatus.READ_ONLY)
    for status in (TenantStatus.SUSPENDED, TenantStatus.EXPORTING):
        set_status(db, left, status)
    installer = publisher.installer()
    applied = await installer.apply(migrator, publisher.payload(DOCUMENT))
    assert applied.event_id is not None
    assert told(db) == {}  # فعال‌سازی کوتاه است و قفل هیچ کسب‌وکاری را نمی‌گیرد
    assert await installer.fan_out(migrator, applied.event_id, batch=2) == 6
    assert told(db) == {tenant.id: 1 for tenant in city[:-1]}
    assert await installer.fan_out(migrator, applied.event_id) == 0


async def test_two_installers_finishing_the_same_news(
    db: Database, city: list[SeedTenant], publisher: Publisher, migrator: AsyncEngine
) -> None:
    installer = publisher.installer()
    applied = await installer.apply(migrator, publisher.payload(DOCUMENT))
    event_id = applied.event_id
    assert event_id is not None
    counts = await race(3, lambda _: installer.fan_out(migrator, event_id, batch=2))
    assert sum(n for n in counts if isinstance(n, int)) == len(city), counts
    assert told(db) == {tenant.id: 1 for tenant in city}


async def test_an_interrupted_fan_out_is_finished_by_applying_again(
    db: Database, city: list[SeedTenant], publisher: Publisher, migrator: AsyncEngine
) -> None:
    """خاموشی میان راه: فعال‌سازی انجام شده و فقط چند کسب‌وکار خبر دارند؛ اجرای دوبارهٔ همان فرمان بقیه را می‌رساند."""
    first = await publisher.apply(migrator, DOCUMENT)
    with db.connect("hk_migrator") as conn:
        conn.execute("SELECT rules.package_fanout(%s, 3)", (first.event_id,))
    assert len(told(db)) == 3
    again = await publisher.apply(migrator, DOCUMENT)
    assert (again.event_id, again.golden) == (first.event_id, None)
    assert again.event_id is not None
    assert await publisher.installer().fan_out(migrator, again.event_id) == len(city) - 3


async def test_news_of_an_interrupted_install_goes_out_with_the_next_one(
    db: Database, city: list[SeedTenant], publisher: Publisher, migrator: AsyncEngine
) -> None:
    """نصب پس از فعال‌سازی قطع شده و keyring تازه‌تر رسیده است: همان بسته دیگر پذیرفته نیست، پس خبرش نباید به اجرای
    دوبارهٔ همان فرمان بسته باشد."""
    first = await publisher.apply(migrator, DOCUMENT)
    with db.connect("hk_migrator") as conn:
        conn.execute("SELECT rules.package_fanout(%s, 3)", (first.event_id,))
    old = publisher.package(DOCUMENT)
    publisher.ring = ring_of(publisher.authority, 2)
    installer = publisher.installer()
    general = installer.verify(
        publisher.package(content("ir.general", [rule("retention.accounting_records.years", 10)]))
    )
    with pytest.raises(UntrustedDocumentError) as caught:
        installer.verify(old)
    assert caught.value.reason is Refusal.ROLLBACK
    second = await installer.apply(migrator, general)
    assert await installer.announce(migrator, batch=2) == len(city) * 2 - 3
    assert told(db) == {tenant.id: 2 for tenant in city}
    heard = rows(db, "SELECT DISTINCT payload ->> 'package_event_id' AS id FROM core.outbox_event")
    assert {row["id"] for row in heard} == {str(first.event_id), str(second.event_id)}
    assert await installer.announce(migrator) == 0


async def test_only_the_latest_activation_is_announced(
    db: Database, city: list[SeedTenant], publisher: Publisher, migrator: AsyncEngine
) -> None:
    installer = publisher.installer()
    await publisher.apply(migrator, DOCUMENT)
    newer = await publisher.apply(migrator, content(values=[rule(WAGE, irr("1200000"))], seq=2))
    await publisher.apply(migrator, content("ir.general", [rule("retention.accounting_records.years", 10)]))
    await installer.withdraw_code(migrator, "ir.general", "مقدار این بسته نادرست بود")
    assert await installer.announce(migrator) == len(city)
    heard = rows(db, "SELECT DISTINCT payload ->> 'package_event_id' AS id FROM core.outbox_event")
    assert [row["id"] for row in heard] == [str(newer.event_id)]


async def test_old_news_is_not_told_again(
    db: Database, city: list[SeedTenant], publisher: Publisher, migrator: AsyncEngine
) -> None:
    """پس از پاک شدن رویدادهای کهنه، «نشنیده» و «شنیده و پاک‌شده» یک شکل دارند؛ خبر دوم محاسبهٔ دوباره راه می‌اندازد."""
    await publisher.apply(migrator, DOCUMENT)
    with db.admin() as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute(
            "UPDATE rules.package_event SET occurred_at = occurred_at - r.min_period - interval '1 minute'"
            " FROM core.retention_class r WHERE r.code = 'outbox'"
        )
    assert await publisher.installer().announce(migrator) == 0
    assert told(db) == {}


async def test_only_an_activation_is_news(db: Database, publisher: Publisher, migrator: AsyncEngine) -> None:
    await publisher.apply(migrator, DOCUMENT)
    [installed] = rows(db, "SELECT id FROM rules.package_event WHERE to_status = 'installed'")
    with pytest.raises(DBAPIError, match="HK_RULES_FANOUT_EVENT"):
        await publisher.installer().fan_out(migrator, installed["id"])


async def test_the_event_has_the_shape_modules_expect(
    db: Database, tenant_a: SeedTenant, publisher: Publisher, migrator: AsyncEngine
) -> None:
    installer = publisher.installer()
    applied = await installer.apply(migrator, publisher.payload(DOCUMENT))
    assert applied.event_id is not None
    await installer.fan_out(migrator, applied.event_id)
    [row] = rows(db, "SELECT * FROM core.outbox_event WHERE event_type = 'rules.package.activated'")
    event = RulesPackageActivated.model_validate(row["payload"])
    assert (event.code, event.seq, event.package_event_id) == ("ir.payroll", 1, applied.event_id)
    assert row["aggregate_id"] == event.package_id
    assert "rules.package.activated" in {code for spec in registry.load_specs() for code in spec.publishes}
    waiting = rows(db, "SELECT subscriber, status FROM core.outbox_delivery WHERE event_id = %s ORDER BY 1", row["id"])
    assert [d["subscriber"] for d in waiting] == ["rules.calendar_sync", "rules.retro_scan"]
