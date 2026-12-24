"""جدول ثبت قطعی در تراکنش دستیار درج نمی‌پذیرد (INV-AUTHZ-08؛ ۱۰ C-AS-02).

لایهٔ دوم است: لایهٔ نخست این است که ابزارهای دستیار سرویس ثبت را صدا نمی‌زنند. این‌جا همان تراکنش محصول با
`actor_via` دستیار به همهٔ جدول‌هایی که نگهبان دارند درج می‌زند.
"""

from __future__ import annotations

from typing import Any, get_args

import psycopg
import pytest
from sqlalchemy import text
from tests.support.database import Database
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.kernel.context import ActorVia, TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ProblemError

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-AUTHZ-08"), pytest.mark.usefixtures("db_router")]
POSTING = {
    "ledger.journal", "ledger.journal_line", "ledger.account", "ledger.fiscal_year", "inventory.stock_move",
    "sales.invoice", "purchase.invoice", "treasury.money_document", "tax.invoice", "payroll.run",
    "assets.depreciation_run", "rules.param_override",
}  # fmt: skip


def guarded(db: Database) -> list[dict[str, Any]]:
    """نگهبان‌های بی شرط `WHEN`؛ جدول‌هایی که پیش‌نویس هم دارند فقط وضعیت غیرپیش‌نویس را رد می‌کنند."""
    return rows(
        db,
        "SELECT tgrelid::regclass::text AS name, tgqual IS NULL AS always, tgenabled FROM pg_trigger"
        " WHERE tgname = '0_actor_via_guard'",
    )


async def test_inv_authz_08_a_posting_table_refuses_an_insert_of_the_assistant(
    db: Database, tenant_a: SeedTenant
) -> None:
    found = guarded(db)
    assert {row["name"] for row in found} >= POSTING
    assert {row["tgenabled"] for row in found} <= {"O", b"O"}
    tables = sorted(row["name"] for row in found if row["always"])
    assert len(tables) > 20
    for via in get_args(ActorVia):
        for name in tables if via != "direct" else ["ledger.journal"]:
            with pytest.raises(ProblemError) as refused:
                async with unit_of_work(ctx_for(tenant_a.owner, actor_via=via), TxMode.WRITE) as uow:
                    await uow.session.execute(text(f"INSERT INTO {name} DEFAULT VALUES"))
            # همان درج ناقص از راه مستقیم به قید ستون‌ها می‌رسد، نه به نگهبان
            assert ("HK_CORE_ACTOR_VIA" in str(refused.value.__cause__)) is (via != "direct"), (via, name)


def test_a_value_nobody_knows_is_not_direct(db: Database, tenant_a: SeedTenant) -> None:
    with db.connect("hk_app") as conn:
        conn.execute(
            "SELECT set_config('app.tenant_id', %s, true), set_config('app.actor_via', 'robot', true)",
            (str(tenant_a.id),),
        )
        with pytest.raises(psycopg.DatabaseError, match="HK_CORE_ACTOR_VIA"):
            conn.execute("INSERT INTO ledger.journal DEFAULT VALUES")
