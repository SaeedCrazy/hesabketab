"""برنامه قواعد سراسری را فقط می‌خواند و جایگزین هر کسب‌وکار را فقط خودش می‌بیند (INV-RUL-11، INV-CMP-01)."""

from __future__ import annotations

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.support.database import Database
from tests.support.rules import Publisher, content, irr, rule
from tests.support.runtime import rows
from tests.support.settings import scoped
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-RUL-11")]
GLOBAL = ["param_def", "package", "param_value", "golden_test", "golden_run", "package_event"]


@pytest.mark.parametrize("role", ["hk_app", "hk_readonly", "hk_dispatcher"])
def test_runtime_roles_cannot_write_global_rules(db: Database, role: str) -> None:
    found = rows(
        db,
        "SELECT table_name, privilege_type FROM information_schema.role_table_grants"
        " WHERE table_schema = 'rules' AND grantee = %s AND table_name = ANY (%s) AND privilege_type <> 'SELECT'",
        role, GLOBAL,
    )  # fmt: skip
    assert found == []
    callable_ = rows(
        db, "SELECT has_function_privilege(%s, 'rules.package_fanout(uuid,integer)', 'EXECUTE') AS allowed", role
    )
    assert callable_ == [{"allowed": False}]


async def test_the_application_cannot_touch_an_installed_package(
    db: Database, publisher: Publisher, migrator: AsyncEngine
) -> None:
    await publisher.apply(migrator, content(values=[rule("payroll.wage.min_daily", irr("1000000"))]))
    for statement in (
        "UPDATE rules.package SET status = 'withdrawn', end_reason = 'دلیل ساختگی برای آزمون'",
        'UPDATE rules.param_value SET value = \'{"amount":"1","unit":"IRR"}\'',
        "DELETE FROM rules.golden_test",
        "INSERT INTO rules.golden_run (package_id, engine_version, runner, outcome, total, passed, failed)"
        " SELECT id, '2027.1.0', 'manual', 'passed', 1, 1, 0 FROM rules.package",
        "SELECT rules.package_fanout(id, 10) FROM rules.package_event",
    ):
        with db.connect("hk_app") as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(statement)


@pytest.mark.inv("INV-RUL-12")
async def test_an_override_belongs_to_one_business(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    """حتی با شناسهٔ دقیق ردیف، زمینهٔ کسب‌وکار دیگر نه می‌بیند و نه عوض می‌کند."""
    with scoped(db, tenant_a.id) as conn:
        conn.execute(
            "INSERT INTO rules.param_override (tenant_id, scope_level, key, effective_from, value, basis_kind,"
            " basis_ref, created_by, approved_by, company_id) VALUES (%s, 'company', 'payroll.leave.hours_per_day',"
            " '2026-03-21', '{\"v\":\"8\"}', 'company_policy', 'آیین‌نامهٔ داخلی', %s, %s, %s)",
            (tenant_a.id, tenant_a.owner.user_id, tenant_a.owner.user_id, tenant_a.company_id),
        )
    async with unit_of_work(ctx_for(tenant_b.owner), TxMode.WRITE) as uow:
        assert (await uow.session.execute(text("SELECT count(*) FROM rules.param_override"))).scalar_one() == 0
        changed = await uow.session.execute(text("UPDATE rules.param_override SET basis_ref = 'تغییر'"))
        assert changed.rowcount == 0  # type: ignore[attr-defined]
