"""سقف طرح و ماژول خاموش (INV-TEN-12): سقف را پایگاه داده هنگام COMMIT می‌سنجد و شرکت آزمایشی شمرده نمی‌شود."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from uuid import UUID

import pytest
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.runtime import rows
from tests.support.tenancy import ControlDesk, wired
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.contracts.control.v1 import EntitlementView
from hesabketab.core.api.tenancy_companies import (
    BranchCreate,
    BranchPatch,
    BranchService,
    CompanyCreate,
    CompanyPatch,
    CompanyService,
)
from hesabketab.core.api.tenancy_state import DesiredStateApplier
from hesabketab.core.domain.tenancy import CompanyKind
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.meta import feature_source
from hesabketab.kernel.installed import InstalledModules, installed_modules
from hesabketab.kernel.modules import Role
from hesabketab.kernel.ports import entitlement_gate

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-TEN-12")]
DESK = ControlDesk()


@pytest.fixture(autouse=True)
def _process(db_router: DbRouter) -> Iterator[None]:
    with wired(Role.API):
        yield


def companies() -> CompanyService:
    """فقط هستهٔ این برش؛ قلاب شرکت ماژول‌های دیگر آزمون خودشان را دارند."""
    modules = installed_modules()
    core = [s for s in modules if s.name == "core"]
    return CompanyService(InstalledModules.of(core, modules.resolve))


async def plan(tenant: SeedTenant, version: int = 1, **limits: int | EntitlementView) -> None:
    listed = tuple(
        value if isinstance(value, EntitlementView) else EntitlementView(key=key.replace("__", "."), limit=value)
        for key, value in limits.items()
    )
    await DesiredStateApplier(DESK.documents()).apply(DESK.state_of(tenant, version, entitlements=listed))


async def open_company(tenant: SeedTenant, code: str, kind: CompanyKind = "live") -> UUID:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        return (await companies().create(uow, CompanyCreate(code=code, name=f"شرکت {code}"), kind=kind)).id


async def open_branch(tenant: SeedTenant, company_id: UUID, code: str) -> UUID:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        body = BranchCreate(company_id=company_id, code=code, name=f"شعبهٔ {code}")
        return (await BranchService().create(uow, body)).id


async def test_the_last_free_place_goes_to_one_of_many(db: Database, tenant_a: SeedTenant) -> None:
    await plan(tenant_a, core__companies=2)
    results = await race(4, lambda n: open_company(tenant_a, f"c{n}"))
    assert sorted(str(type(r).__name__) for r in results) == ["ProblemError"] * 3 + ["UUID"]
    for error in failures(results):
        assert isinstance(error, ProblemError)
        assert error.code is ErrorCode.ENTITLEMENT_LIMIT_REACHED
    with db.admin() as conn:
        left = conn.execute("SELECT count(*) FROM core.company WHERE tenant_id = %s", (tenant_a.id,)).fetchone()
        orphans = conn.execute("SELECT count(*) FROM core.branch WHERE tenant_id = %s", (tenant_a.id,)).fetchone()
    assert (left, orphans) == ((2,), (2,))


async def test_a_rehearsal_company_and_its_branches_are_free(db: Database, tenant_a: SeedTenant) -> None:
    await plan(tenant_a, core__companies=1, core__branches=1)
    rehearsal = await open_company(tenant_a, "try", kind="rehearsal")
    await open_branch(tenant_a, rehearsal, "second")
    with pytest.raises(ProblemError) as full:
        await open_company(tenant_a, "real")
    assert full.value.code is ErrorCode.ENTITLEMENT_LIMIT_REACHED
    with pytest.raises(ProblemError):
        await open_branch(tenant_a, tenant_a.company_id, "second")


async def test_a_limit_below_the_present_use_removes_nothing_and_stops_growth(
    db: Database, tenant_a: SeedTenant
) -> None:
    extra = [await open_branch(tenant_a, tenant_a.company_id, f"b{n}") for n in range(3)]
    await plan(tenant_a, core__branches=2)
    ctx = ctx_for(tenant_a.owner)
    service = BranchService()
    async with unit_of_work(ctx, TxMode.READ) as uow:
        assert all([(await service.get(uow, branch)).is_active for branch in extra])
    with pytest.raises(ProblemError) as full:
        await open_branch(tenant_a, tenant_a.company_id, "b9")
    assert full.value.code is ErrorCode.ENTITLEMENT_LIMIT_REACHED
    for branch in extra[:2]:  # بستن همیشه ممکن است و جا باز می‌کند
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            await service.update(uow, branch, BranchPatch(is_active=False), expected_version=1)
    await plan(tenant_a, 2, core__branches=3)
    await open_branch(tenant_a, tenant_a.company_id, "b9")


async def test_a_closed_company_does_not_hold_the_place_of_a_branch(db: Database, tenant_a: SeedTenant) -> None:
    """آخرین شعبهٔ شرکت بسته نمی‌شود؛ پس خود شرکت که بسته شد، شعبه‌هایش هم شمرده نمی‌شوند تا دوباره باز شود."""
    second, ctx = await open_company(tenant_a, "second"), ctx_for(tenant_a.owner)
    await plan(tenant_a, core__branches=2)

    async def turn(*, on: bool, version: int) -> None:
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            await companies().update(uow, second, CompanyPatch(is_active=on), expected_version=version)

    with pytest.raises(ProblemError):
        await open_branch(tenant_a, tenant_a.company_id, "b1")
    await turn(on=False, version=1)
    extra = await open_branch(tenant_a, tenant_a.company_id, "b1")
    with pytest.raises(ProblemError) as full:
        await turn(on=True, version=2)
    assert full.value.code is ErrorCode.ENTITLEMENT_LIMIT_REACHED
    async with unit_of_work(ctx, TxMode.WRITE) as uow:
        await BranchService().update(uow, extra, BranchPatch(is_active=False), expected_version=1)
    await turn(on=True, version=2)


async def test_a_soft_limit_does_not_block(db: Database, tenant_a: SeedTenant) -> None:
    await plan(tenant_a, x=EntitlementView(key="core.companies", limit=1, enforcement="soft"))
    await open_company(tenant_a, "second")
    assert len(rows(db, "SELECT 1 FROM core.company WHERE tenant_id = %s", tenant_a.id)) == 2


async def test_the_gate_and_the_features_follow_the_signed_state(db: Database, tenant_a: SeedTenant) -> None:
    await plan(tenant_a, core__branches=7, a=EntitlementView(key="modules.pos", enabled=False))
    gate = entitlement_gate.get()
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        assert await gate.limit(uow, "core.branches") == 7
        assert await gate.limit(uow, "core.companies") is None
        with pytest.raises(ProblemError) as off:
            await gate.require_module(uow, "pos")
        assert off.value.code is ErrorCode.ENTITLEMENT_MODULE_DISABLED
        assert "modules.pos" not in await feature_source.get().features(uow)
    await plan(tenant_a, 2, a=EntitlementView(key="modules.pos"))
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        await gate.require_module(uow, "pos")
        assert "modules.pos" in await feature_source.get().features(uow)


async def test_the_last_company_and_branch_stay_open_even_in_a_race(db: Database, tenant_a: SeedTenant) -> None:
    second = await open_company(tenant_a, "second")
    ctx = ctx_for(tenant_a.owner)

    async def close(n: int) -> None:
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            company = (tenant_a.company_id, second)[n]
            await companies().update(uow, company, CompanyPatch(is_active=False), expected_version=1)

    (error,) = failures(await race(2, close))
    assert isinstance(error, ProblemError)
    assert error.code is ErrorCode.COMPANY_LAST_ACTIVE
    with pytest.raises(ProblemError) as last:
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            await BranchService().update(uow, tenant_a.branch_id, BranchPatch(is_active=False), expected_version=1)
    assert last.value.code is ErrorCode.BRANCH_LAST_ACTIVE


@pytest.mark.parametrize("kind", ["company", "branch"])
async def test_a_second_closing_waits_for_the_first(kind: str, db: Database, tenant_a: SeedTenant) -> None:
    """هم‌پوشانی قطعی: بستن دوم وقتی می‌شمارد که اولی هنوز commit نکرده است و هر دو فعال دیده می‌شوند."""
    ctx, reached, go_on = ctx_for(tenant_a.owner), asyncio.Event(), asyncio.Event()
    if kind == "company":
        both = (tenant_a.company_id, await open_company(tenant_a, "second"))
        refused = ErrorCode.COMPANY_LAST_ACTIVE
    else:
        both = (tenant_a.branch_id, await open_branch(tenant_a, tenant_a.company_id, "second"))
        refused = ErrorCode.BRANCH_LAST_ACTIVE

    async def close(n: int, hold: asyncio.Event | None = None) -> None:
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            if kind == "company":
                await companies().update(uow, both[n], CompanyPatch(is_active=False), expected_version=1)
            else:
                await BranchService().update(uow, both[n], BranchPatch(is_active=False), expected_version=1)
            if hold is not None:
                reached.set()
                await hold.wait()

    first = asyncio.create_task(close(0, go_on))
    second = None
    try:
        await asyncio.wait_for(reached.wait(), 10)
        second = asyncio.create_task(close(1))
        await asyncio.sleep(0.5)
        assert not second.done()
    finally:
        go_on.set()
        await first
    with pytest.raises(ProblemError) as last:
        await asyncio.wait_for(second, 10)
    assert last.value.code is refused
    active = f"SELECT id FROM core.{kind} WHERE tenant_id = %s AND is_active"
    assert [row["id"] for row in rows(db, active, tenant_a.id)] == [both[1]]
