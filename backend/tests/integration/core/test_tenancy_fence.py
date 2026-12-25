"""حصار نوشتن کسب‌وکار غیرفعال (INV-TEN-11): وضعیت از خود `core.tenant` خوانده می‌شود، نه از کش فرایند."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tests.support.database import Database
from tests.support.runtime import rows
from tests.support.tenancy import ControlDesk, wired
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.core.api.tenancy_companies import CompanyCreate, CompanyService
from hesabketab.core.api.tenancy_state import DesiredStateApplier
from hesabketab.kernel.context import TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.db_errors import map_db_error
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-TEN-11"), pytest.mark.inv("INV-API-11")]
DESK = ControlDesk()


@pytest.fixture(autouse=True)
def _process(db_router: DbRouter) -> Iterator[None]:
    with wired():
        yield


async def to(tenant: SeedTenant, version: int, status: str) -> None:
    applier = DesiredStateApplier(DESK.documents())
    assert await applier.apply(DESK.state_of(tenant, version, status=status)) == "applied"


async def add(uow: UnitOfWork, code: str) -> None:
    await CompanyService().create(uow, CompanyCreate(code=code, name="شرکت"))


@asynccontextmanager
async def refused() -> AsyncIterator[None]:
    with pytest.raises((ProblemError, DBAPIError)) as error:
        yield
    found = error.value
    problem = found if isinstance(found, ProblemError) else map_db_error(found)
    assert problem is not None
    assert problem.code is ErrorCode.TENANT_READ_ONLY


@pytest.mark.parametrize("status", ["read_only", "suspended", "exporting", "archived"])
async def test_a_stale_routing_cache_cannot_write(db: Database, tenant_a: SeedTenant, status: str) -> None:
    """فرایند هنوز «فعال» می‌بیند (نما تا ۳۰ ثانیه کهنه است) و تراکنش READ WRITE باز می‌کند؛ پایگاه داده رد می‌کند."""
    await to(tenant_a, 1, status)
    stale = ctx_for(tenant_a.owner)
    assert stale.tenant is not None
    assert stale.tenant.status is TenantStatus.ACTIVE
    async with refused(), unit_of_work(stale, TxMode.WRITE) as uow:
        await add(uow, "late")
    assert rows(db, "SELECT 1 FROM core.company WHERE tenant_id = %s AND code = 'late'", tenant_a.id) == []


async def test_a_statement_without_rows_is_refused_too(tenant_a: SeedTenant) -> None:
    await to(tenant_a, 1, "read_only")
    async with refused(), unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        await uow.session.execute(text("UPDATE core.company SET name = 'x' WHERE id = :id"), {"id": uuid4()})


async def test_the_desired_state_scope_is_not_a_way_around(tenant_a: SeedTenant) -> None:
    """حوزهٔ `desired_state` فقط در همان تراکنشی باز است که `core.apply_desired_state` سند تازه‌ای نشانده باشد."""
    await to(tenant_a, 1, "read_only")
    for scope in (WriteScope.desired_state(), WriteScope.route("core.no.such.route")):
        async with refused(), unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE, write_scope=scope) as uow:
            await add(uow, "trick")


async def test_coming_back_opens_the_door(db: Database, tenant_a: SeedTenant) -> None:
    await to(tenant_a, 1, "suspended")
    await to(tenant_a, 2, "active")
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        await add(uow, "again")
    assert len(rows(db, "SELECT 1 FROM core.company WHERE tenant_id = %s AND code = 'again'", tenant_a.id)) == 1


async def test_a_transaction_that_began_before_the_stop(db: Database, tenant_a: SeedTenant) -> None:
    """هر دستور وضعیت همان لحظه را می‌خواند: تراکنش باز پس از توقف دیگر چیزی نمی‌نویسد و کار نیمه‌اش برمی‌گردد."""
    wrote, stopped = asyncio.Event(), asyncio.Event()

    async def writer() -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            try:
                await add(uow, "first")
            finally:
                wrote.set()
            await stopped.wait()
            await add(uow, "second")

    async def stopper() -> None:
        await wrote.wait()
        try:
            await to(tenant_a, 1, "exporting")
        finally:
            stopped.set()

    outcome, stop = await asyncio.gather(writer(), stopper(), return_exceptions=True)
    assert stop is None, stop
    assert isinstance(outcome, ProblemError | DBAPIError)
    assert rows(db, "SELECT 1 FROM core.company WHERE tenant_id = %s AND code IN ('first','second')", tenant_a.id) == []


async def test_reading_goes_on_except_for_an_archive(tenant_a: SeedTenant) -> None:
    for version, status in enumerate(("read_only", "suspended", "exporting"), start=1):
        await to(tenant_a, version, status)
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
            assert await uow.session.scalar(text("SELECT count(*) FROM core.company")) == 1
