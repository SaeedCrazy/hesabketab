"""دامنهٔ انتساب: شکل ردیف، آنچه سرویس می‌پذیرد، زمان اعتبار و فهرست‌هایی که محدود می‌شوند (INV-AUTHZ-03، INV-AUTHZ-04)."""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from tests.support.authz import DIMENSIONS, assign, new_role, scope_row
from tests.support.database import Database
from tests.support.identity import Person, person
from tests.support.numbering import ensure, series_spec
from tests.support.problems import raises_problem
from tests.support.runtime import rows
from tests.support.tenants import Member, SeedTenant, ctx_for, just_now

from hesabketab.core.api.authz import AuthzService
from hesabketab.core.api.authz_roles import AssignmentScopes, RoleAssignmentCreated, RoleAssignmentIn, RoleService
from hesabketab.core.api.numbering import SeriesScope, SeriesService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.authorizer import ScopeRef
from hesabketab.kernel.http.errors import ErrorCode

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router", "real_authorizer")]
AUTHZ, ROLES = AuthzService(), RoleService()
READ = "core.numbering.read"  # بُعد شرکت و شعبه دارد


def limits(**ids: Collection[UUID]) -> dict[str, list[str]]:
    return {f"{d}_ids": [str(i) for i in ids.get(d, ())] for d in DIMENSIONS}


async def give(
    tenant: SeedTenant, who: Person, role: UUID, scopes: dict[str, list[str]] | None, **times: Any
) -> RoleAssignmentCreated:
    body = RoleAssignmentIn.model_validate({"role_id": role, "scopes": scopes, **times})
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        return await ROLES.assign(uow, who.membership_id, body)


async def allowed(member: Member, permission: str, scope: ScopeRef) -> bool:
    async with unit_of_work(ctx_for(member), TxMode.READ) as uow:
        return await AUTHZ.holds(uow, permission, scope)


def company_of(db: Database, tenant: SeedTenant) -> tuple[UUID, UUID]:
    """شرکت دوم با یک شعبه."""
    company_id, branch_id = uuid4(), uuid4()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.company (id, tenant_id, code, name, legal_name) VALUES (%s, %s, 'two', 'دوم', 'دوم')",
            (company_id, tenant.id),
        )
        conn.execute(
            "INSERT INTO core.branch (id, tenant_id, company_id, code, name) VALUES (%s, %s, %s, 'b2', 'شعبهٔ دوم')",
            (branch_id, tenant.id, company_id),
        )
    return company_id, branch_id


# ---------------------------------------------------------------- شکل ردیف


@pytest.mark.inv("INV-AUTHZ-03")
def test_inv_authz_03_a_scope_row_names_one_value_in_its_own_dimension(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    who = person(db, tenant_a)
    assignment = assign(db, tenant_a, who.membership_id, new_role(db, tenant_a, READ))
    insert = (
        "INSERT INTO core.role_assignment_scope (tenant_id, assignment_id, dimension, company_id, branch_id)"
        " VALUES (%s, %s, %s, %s, %s)"
    )
    for dimension, company_id, branch_id in (
        ("branch", tenant_a.company_id, None),  # بُعد و ستون یکی نیستند
        ("company", None, None),
        ("company", tenant_a.company_id, tenant_a.branch_id),
        ("galaxy", tenant_a.company_id, None),
    ):
        with db.admin() as conn, pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(insert, (tenant_a.id, assignment, dimension, company_id, branch_id))
    for dimension, value in (("company", tenant_b.company_id), ("branch", tenant_b.branch_id)):
        with db.admin() as conn, pytest.raises(psycopg.errors.ForeignKeyViolation):
            scope_row(conn, tenant_a, assignment, dimension, value)
    with db.admin() as conn:
        scope_row(conn, tenant_a, assignment, "company", tenant_a.company_id)
    with db.admin() as conn, pytest.raises(psycopg.errors.UniqueViolation):
        scope_row(conn, tenant_a, assignment, "company", tenant_a.company_id)


@pytest.mark.inv("INV-AUTHZ-03")
async def test_inv_authz_03_a_missing_scope_never_means_everywhere(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    who, role = person(db, tenant_a), new_role(db, tenant_a, READ)
    with pytest.raises(ValueError, match="scopes"):
        RoleAssignmentIn.model_validate({"role_id": role})  # ننوشتن دامنه پذیرفته نیست، null یعنی همه‌جا
    with pytest.raises(ValueError, match="everywhere"):
        AssignmentScopes.model_validate(limits())
    for scopes, pointer, code in (
        (limits(company=[uuid4()]), "/scopes/company_ids", ErrorCode.REFERENCE_NOT_FOUND),
        (limits(company=[tenant_b.company_id]), "/scopes/company_ids", ErrorCode.REFERENCE_NOT_FOUND),
        (limits(branch=[tenant_b.branch_id]), "/scopes/branch_ids", ErrorCode.REFERENCE_NOT_FOUND),
        (limits(warehouse=[uuid4()]), "/scopes/company_ids", ErrorCode.VALIDATION_MISSING),
    ):  # fmt: skip
        with raises_problem(ErrorCode.VALIDATION_FAILED) as caught:
            await give(tenant_a, who, role, scopes)
        assert (pointer, code) in [(e.pointer, e.code) for e in caught.value.errors or ()]
    assert rows(db, "SELECT 1 FROM core.role_assignment WHERE membership_id = %s", who.membership_id) == []

    # شعبه، شرکتش را هم محدود می‌کند؛ وگرنه مجوزی که فقط بُعد شرکت دارد همهٔ شرکت‌ها را باز می‌کرد
    other, branch = company_of(db, tenant_a)
    given = await give(tenant_a, who, role, limits(branch=[branch]))
    assert given.scopes is not None
    assert (given.scopes.company_ids, given.scopes.branch_ids) == ([other], [branch])
    with raises_problem(ErrorCode.VALIDATION_FAILED):
        await give(tenant_a, who, role, limits(company=[tenant_a.company_id], branch=[branch]))


# ---------------------------------------------------------------- زمان


@pytest.mark.inv("INV-AUTHZ-04")
async def test_an_assignment_that_ends_during_a_request(db: Database, tenant_a: SeedTenant) -> None:
    """یک درخواست از آغاز تا پایان یک جواب می‌گیرد (زمان آغاز تراکنش) و درخواست بعدی دیگر راه ندارد."""
    who, role = person(db, tenant_a), new_role(db, tenant_a, READ)
    everywhere = ScopeRef(company_id=tenant_a.company_id, branch_id=tenant_a.branch_id)
    given = await give(tenant_a, who, role, None, valid_to=just_now() + timedelta(seconds=1.2))
    assert given.in_force
    async with unit_of_work(ctx_for(who.member), TxMode.READ) as uow:
        assert await AUTHZ.holds(uow, READ, everywhere)
        await asyncio.sleep(1.4)
        AUTHZ.forget(uow)
        assert await AUTHZ.holds(uow, READ, everywhere)
    assert not await allowed(who.member, READ, everywhere)

    planned = await give(tenant_a, who, role, None, valid_from=just_now() + timedelta(hours=1))
    assert not planned.in_force
    assert not await allowed(who.member, READ, everywhere)
    past = await give(tenant_a, who, role, None, valid_from=just_now() - timedelta(days=30))
    assert past.valid_from > just_now() - timedelta(minutes=1)  # دسترسی به عقب داده نمی‌شود
    assert await allowed(who.member, READ, everywhere)
    with raises_problem(ErrorCode.VALIDATION_FAILED):
        await give(tenant_a, who, role, None, valid_to=just_now() - timedelta(seconds=1))


# ---------------------------------------------------------------- فهرست


@pytest.mark.inv("INV-AUTHZ-05")
async def test_a_branch_member_reading_a_company_wide_list(db: Database, tenant_a: SeedTenant) -> None:
    """ردیفی که شعبه ندارد (سری شرکت) بیرون از دامنهٔ کسی است که به یک شعبه محدود شده؛ نبودن شعبه «همه» نیست."""
    other, branch = company_of(db, tenant_a)
    here = {"scope": SeriesScope.BRANCH, "branch_id": tenant_a.branch_id}
    wide = await ensure(tenant_a, series_spec(tenant_a))
    local = await ensure(tenant_a, series_spec(tenant_a, code="local", pattern="{branch}-{seq}", **here))
    role = new_role(db, tenant_a, READ)
    by_branch, by_company, elsewhere = (person(db, tenant_a) for _ in range(3))
    await give(tenant_a, by_branch, role, limits(branch=[tenant_a.branch_id]))
    await give(tenant_a, by_company, role, limits(company=[tenant_a.company_id]))
    await give(tenant_a, elsewhere, role, limits(company=[other], branch=[branch]))

    async def listed(who: Person) -> set[UUID]:
        async with unit_of_work(ctx_for(who.member), TxMode.READ) as uow:
            stmt = await SeriesService().list_series(uow)
            return {row.id for row in await uow.session.execute(stmt)}

    assert await listed(by_company) == {wide, local}
    assert await listed(by_branch) == {local}
    assert await listed(elsewhere) == set()
    # دو انتساب «یا» می‌شوند، نه «و»
    await give(tenant_a, elsewhere, role, limits(branch=[tenant_a.branch_id]))
    assert await listed(elsewhere) == {local}


@pytest.mark.inv("INV-AUTHZ-04")
async def test_a_cost_centre_limit_counts_only_where_the_permission_knows_cost_centres(
    db: Database, tenant_a: SeedTenant
) -> None:
    report, post = "ledger.report.read", "ledger.journal.post"
    known = {r["code"]: set(r["scope_dimensions"]) for r in rows(db, "SELECT * FROM core.permission")}
    assert "cost_center" in known[report]
    assert "cost_center" not in known[post]
    centre, company_id = uuid4(), tenant_a.company_id
    who = person(db, tenant_a)
    assignment = assign(db, tenant_a, who.membership_id, new_role(db, tenant_a, report, post), company=[company_id])
    with db.admin() as conn:
        conn.execute("SET session_replication_role = replica")  # مرکز هزینه مال حسابداری است که هنوز ساخته نشده
        scope_row(conn, tenant_a, assignment, "cost_center", centre)
    assert await allowed(who.member, report, ScopeRef(company_id=company_id, cost_center_id=centre))
    assert not await allowed(who.member, report, ScopeRef(company_id=company_id, cost_center_id=uuid4()))
    assert not await allowed(who.member, report, ScopeRef(company_id=company_id))  # گزارش بی مرکز هزینه، همه را دارد
    assert await allowed(who.member, post, ScopeRef(company_id=company_id))


@pytest.mark.inv("INV-AUTHZ-04")
async def test_a_role_with_every_permission_can_be_limited_too(db: Database, tenant_a: SeedTenant) -> None:
    other, _ = company_of(db, tenant_a)
    who = person(db, tenant_a)
    assign(db, tenant_a, who.membership_id, "owner", company=[tenant_a.company_id])
    assert await allowed(who.member, "core.company.manage", ScopeRef(company_id=tenant_a.company_id))
    assert not await allowed(who.member, "core.company.manage", ScopeRef(company_id=other))
    assert not await allowed(who.member, "core.company.manage", ScopeRef())
    assert await allowed(who.member, "core.role.read", ScopeRef())  # مجوز بی بُعد جایی برای محدود شدن ندارد
    assert not await allowed(who.member, "core.no.such", ScopeRef())
