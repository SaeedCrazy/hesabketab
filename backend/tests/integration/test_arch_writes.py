"""INV-ARCH-08 در زمان اجرا: نگهبان `tests/support/writes.py` روی همهٔ آزمون‌ها نصب است؛ این‌جا خودش آزموده می‌شود."""

from __future__ import annotations

from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import text
from tests.support import writes
from tests.support.database import Database
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.maintenance import replica_transaction
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork, unit_of_work

pytestmark = pytest.mark.db

_CODE = """
from sqlalchemy import text

async def rename(uow, name):
    await uow.session.execute(text("UPDATE core.company SET legal_name = :n"), {"n": name})

async def through_service(uow, name):
    await rename(uow, name)
"""


def module_code(name: str, file: str = "infra.probe") -> Any:
    """کد `_CODE` گویی در `hesabketab.<name>.<file>` نوشته شده است."""
    module = ModuleType(f"hesabketab.{name}.{file}")
    exec(compile(_CODE, module.__name__, "exec"), module.__dict__)  # noqa: S102 — متن ثابت همین آزمون
    return module


@pytest.mark.inv("INV-ARCH-08")
async def test_no_cross_module_writes(db_router: DbRouter, tenant_a: SeedTenant) -> None:
    ctx = ctx_for(tenant_a.owner)
    async with unit_of_work(ctx, TxMode.WRITE) as uow:
        await module_code("core").through_service(uow, "درست")
    with pytest.raises(writes.CrossModuleWriteError, match=r"ledger writes to core\.company"):
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            await module_code("ledger").through_service(uow, "نادرست")


async def test_the_kernel_may_write_only_its_infrastructure(db_router: DbRouter, tenant_a: SeedTenant) -> None:
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        uow.record_audit(AuditEntry(action="core.probe.write"))  # core.audit_log از هسته مجاز است
    with pytest.raises(writes.CrossModuleWriteError, match=r"kernel writes to core\.tenant"):
        writes.check_write("kernel", "UPDATE core.tenant SET status = 'active'")


async def test_fixtures_of_a_test_are_free(uow: UnitOfWork) -> None:
    await uow.session.execute(text("UPDATE core.company SET legal_name = 'x'"))


@pytest.mark.inv("INV-ARCH-08")
async def test_only_the_importer_writes_everywhere_and_only_in_maintenance(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """R-IMPORT: ردیف‌های `.hkx` بی تغییر برمی‌گردند. همین استثنا نه به API می‌رسد و نه به کد دیگر core."""
    insert = "UPDATE parties.party SET name = :n WHERE false"
    importer, neighbour = module_code("core", "infra.export_import"), module_code("core", "infra.other")
    for module in (importer, neighbour):
        module.text = lambda _: text(insert)
    maintenance = replica_transaction(db.admin_dsn, tenant_id=tenant_a.id, request_id="probe")
    async with maintenance as conn:
        await importer.rename(SimpleNamespace(session=conn), "x")
        with pytest.raises(writes.CrossModuleWriteError, match=r"core writes to parties\.party"):
            await neighbour.rename(SimpleNamespace(session=conn), "x")
    with pytest.raises(writes.CrossModuleWriteError, match=r"core writes to parties\.party"):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await importer.rename(uow, "x")
