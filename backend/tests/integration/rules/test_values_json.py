"""مقدار JSON با فیلدهای اجباری، از نصب بسته تا جایگزین (INV-RUL-18)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.support.database import Database
from tests.support.rules import FOLDER, Publisher, content, lookup, ready, rule
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.rules.api.base import RulesService
from hesabketab.rules.api.installer import PackageRefusal, PackageRefusedError

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-RUL-18")]
FORMAT = "tax.eledger.format"
PROFILE: dict[str, Any] = {"requires_books_registration_code": True, "columns": ["a"]}


def profiled(body: Any) -> dict[str, Any]:
    value = rule(FORMAT, {"v": body}, qualifier="journal")
    return content("ir.formats", [value], [lookup(FORMAT, "2026-05-01", {"value": {"v": body}}, qualifier="journal")])


@pytest.mark.parametrize(
    "body",
    [{}, {"requires_books_registration_code": "true"}, {"requires_books_registration_code": None}, "text", [PROFILE]],
)
async def test_a_profile_without_its_fields_is_refused(
    db: Database, publisher: Publisher, migrator: AsyncEngine, body: Any
) -> None:
    with pytest.raises(PackageRefusedError) as caught:
        await publisher.apply(migrator, profiled(body))
    assert caught.value.reason is PackageRefusal.VALUE_INVALID
    assert rows(db, "SELECT 1 FROM rules.package") == []


async def test_the_database_refuses_it_too(db: Database, publisher: Publisher, migrator: AsyncEngine) -> None:
    """بررسی پایتون برای پیام روشن است؛ نگهبان آخر تریگر است."""
    await publisher.apply(migrator, profiled(PROFILE))
    async with migrator.connect() as conn:
        with pytest.raises(DBAPIError, match="HK_RULES_"):
            await conn.exec_driver_sql(
                "INSERT INTO rules.param_value (package_id, key, qualifier, effective_from, value, source_ref,"
                " confidence) SELECT id, 'tax.eledger.format', 'ledger', '2024-03-20', '{\"v\":{}}', 'آزمون', 'high'"
                " FROM rules.package"
            )


async def test_numbers_and_order_survive_the_round_trip(
    db_router: DbRouter, tenant_a: SeedTenant, publisher: Publisher, migrator: AsyncEngine
) -> None:
    body = PROFILE | {
        "columns": ["b", "a"],
        "width": 12,
        "rate": "0.0450",
        "title": "دفتر روزنامه",
        "nested": {"x": []},
    }
    assert (await publisher.apply(migrator, profiled(body))).active
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        found = await (await RulesService().evaluator(uow)).value(FORMAT, date(2026, 5, 1), qualifier="journal")
    assert found.value == {"v": body}


def test_the_ready_packages_match_their_sources(publisher: Publisher) -> None:
    """بستهٔ امضاشدهٔ مخزن همان متن کنارش است؛ ویرایش منبع بی ساختن دوباره این‌جا دیده می‌شود."""
    import json
    import zipfile

    for source in sorted(FOLDER.glob("*.test.json")):
        with zipfile.ZipFile(ready(source.name.removesuffix(".test.json"))) as archive:
            packed = json.loads(archive.read("payload/rules.json"))
        assert packed == json.loads(source.read_text(encoding="utf-8")), source.name
