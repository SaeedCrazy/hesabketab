"""هیچ‌کس بیش از آنچه دارد نمی‌دهد، خودش را بالا نمی‌برد و آخرین مالک نمی‌رود؛ با درخواست‌های هم‌زمان هم (۰۲ §۵.۳)."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from tests.support.authz import DIMENSIONS, assign, membership_of, new_role, role_id
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.identity import Person, person
from tests.support.problems import raises_problem
from tests.support.runtime import rows
from tests.support.tenants import Member, SeedTenant, ctx_for, just_now

from hesabketab.core.api.authz import AuthzService
from hesabketab.core.api.authz_roles import (
    RoleAssignmentIn,
    RoleIn,
    RoleOut,
    RolePatch,
    RolePermissionsIn,
    RoleService,
)
from hesabketab.core.api.identity_members import MemberService
from hesabketab.core.infra.authz import AUTHZ_CACHE, load_catalog
from hesabketab.core.infra.jobs import TenantReader
from hesabketab.core.jobs.authz import forget_changed_roles
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.events import DeliveryStore, Relay, SubscriberRegistry, run_relay_once
from hesabketab.kernel.http.authorizer import ScopeRef
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.jobs.runner import Outcome

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router", "real_authorizer")]
AUTHZ, ROLES, MEMBERS = AuthzService(), RoleService(), MemberService()
ASSIGN, MANAGE, READ = "core.role.assign", "core.role.manage", "core.member.read"


def limits(**ids: list[UUID]) -> dict[str, list[UUID]]:
    return {f"{d}_ids": ids.get(d, []) for d in DIMENSIONS}


async def give(by: Member, membership_id: UUID, role: UUID, scopes: Any = None, **times: Any) -> UUID:
    body = RoleAssignmentIn.model_validate({"role_id": role, "scopes": scopes, **times})
    async with unit_of_work(ctx_for(by), TxMode.WRITE) as uow:
        return (await ROLES.assign(uow, membership_id, body)).id


async def take(by: Member, assignment_id: UUID) -> None:
    async with unit_of_work(ctx_for(by), TxMode.WRITE) as uow:
        await ROLES.unassign(uow, assignment_id)


async def create(by: Member, *permissions: str, **values: Any) -> RoleOut:
    body = RoleIn.model_validate({"name": "نقش تازه", "permissions": list(permissions), **values})
    async with unit_of_work(ctx_for(by), TxMode.WRITE) as uow:
        return await ROLES.create(uow, body)


async def rewrite(by: Member, role: RoleOut, *permissions: str) -> RoleOut:
    async with unit_of_work(ctx_for(by), TxMode.WRITE) as uow:
        body = RolePermissionsIn(permissions=list(permissions))
        return await ROLES.set_permissions(uow, role.id, body, expected_version=role.row_version)


async def switch(by: Member, role: RoleOut, *, on: bool) -> RoleOut:
    async with unit_of_work(ctx_for(by), TxMode.WRITE) as uow:
        return await ROLES.update(uow, role.id, RolePatch(is_active=on), expected_version=role.row_version)


async def holds(who: Member, permission: str, mode: TxMode = TxMode.READ) -> bool:
    async with unit_of_work(ctx_for(who), mode) as uow:
        return await AUTHZ.holds(uow, permission)


def manager(db: Database, tenant: SeedTenant, *permissions: str, **scopes: Any) -> Person:
    who = person(db, tenant)
    assign(db, tenant, who.membership_id, new_role(db, tenant, *permissions), **scopes)
    return who


# ---------------------------------------------------------------- نه بیش از آنچه دارد


async def test_a_role_gets_no_permission_its_maker_lacks(db: Database, tenant_a: SeedTenant) -> None:
    maker = manager(db, tenant_a, MANAGE, READ)
    role = await create(maker.member, READ)
    assert (role.permissions, role.is_system, role.grants_all) == ([READ], False, False)
    for wanted in ([READ, ASSIGN], ["core.sod.manage"]):
        with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
            await create(maker.member, *wanted)
        with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
            await rewrite(maker.member, role, *wanted)
    with raises_problem(ErrorCode.ROLE_UNKNOWN_PERMISSION) as caught:
        await create(maker.member, READ, "core.no.such")
    assert [e.pointer for e in caught.value.errors or ()] == ["/permissions/1"]
    # نقشی که از پیش مجوز بیشتری دارد: نگه داشتن و کم کردنش آزاد است، افزودن نه
    wider = await create(tenant_a.owner, READ, ASSIGN)
    assert (await rewrite(maker.member, wider, READ, ASSIGN, MANAGE)).permissions == sorted([READ, ASSIGN, MANAGE])
    assert (await rewrite(maker.member, role, MANAGE)).permissions == [MANAGE]


async def test_a_role_is_given_only_where_and_as_long_as_the_giver_has_it(db: Database, tenant_a: SeedTenant) -> None:
    company = tenant_a.company_id
    other = uuid4()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.company (id, tenant_id, code, name, legal_name) VALUES (%s, %s, 'two', 'دوم', 'دوم')",
            (other, tenant_a.id),
        )
    numbers = "core.numbering.read"
    local = manager(db, tenant_a, ASSIGN, numbers, company=[company])
    role, target = new_role(db, tenant_a, numbers), person(db, tenant_a)
    with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
        await give(local.member, target.membership_id, role)
    with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
        await give(local.member, target.membership_id, role, limits(company=[company, other]))
    given = await give(local.member, target.membership_id, role, limits(company=[company]))
    wide = await give(tenant_a.owner, target.membership_id, role)
    with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
        await take(local.member, wide)  # آنچه نمی‌توانست بدهد، نمی‌تواند هم بگیرد
    await take(local.member, given)
    await take(local.member, given)  # دوباره بی‌اثر است

    guest = person(db, tenant_a)
    until = just_now() + timedelta(days=2)
    assign(db, tenant_a, guest.membership_id, new_role(db, tenant_a, ASSIGN, numbers), valid_to=until)
    for valid_to in (None, until + timedelta(seconds=1)):
        with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
            await give(guest.member, target.membership_id, role, valid_to=valid_to)
    await give(guest.member, person(db, tenant_a).membership_id, role, valid_to=until)


async def test_nobody_raises_themselves(db: Database, tenant_a: SeedTenant) -> None:
    who = manager(db, tenant_a, ASSIGN, MANAGE, READ)
    same = new_role(db, tenant_a, READ)
    with raises_problem(ErrorCode.ROLE_SELF_ASSIGNMENT):
        await give(who.member, who.membership_id, same)
    admin = person(db, tenant_a)
    assign(db, tenant_a, admin.membership_id, "admin")
    for role in ("owner", "admin"):  # نقش «همهٔ مجوزها» و هر نقشی برای خود
        with pytest.raises(ProblemError) as caught:
            await give(admin.member, admin.membership_id, role_id(db, tenant_a, role))
        assert caught.value.code in {ErrorCode.ROLE_SELF_ASSIGNMENT, ErrorCode.MEMBER_ROLE_NOT_GRANTABLE}
    with raises_problem(ErrorCode.MEMBER_ROLE_NOT_GRANTABLE):
        await give(admin.member, who.membership_id, role_id(db, tenant_a, "owner"))
    # مالک می‌تواند، حتی به خودش
    await give(tenant_a.owner, membership_of(db, tenant_a, tenant_a.owner.user_id), same)
    await give(tenant_a.owner, who.membership_id, role_id(db, tenant_a, "owner"))


async def test_who_cannot_give_a_role_neither_takes_nor_revives_it(db: Database, tenant_a: SeedTenant) -> None:
    """روشن کردن نقش خاموش یعنی دادن آن به دارندگانش؛ و گرفتن دسترسیِ بالادست از او راه بالا رفتن است."""
    helper, senior = manager(db, tenant_a, ASSIGN, MANAGE, READ), person(db, tenant_a)
    strong, weak = await create(tenant_a.owner, READ, "core.sod.manage"), await create(tenant_a.owner, READ)
    held = {role.id: await give(tenant_a.owner, senior.membership_id, role.id) for role in (strong, weak)}
    with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
        await take(helper.member, held[strong.id])
    await take(helper.member, held[weak.id])
    assert rows(db, "SELECT revoked_at FROM core.role_assignment WHERE id = %s", held[strong.id]) == [
        {"revoked_at": None}
    ]
    for role in (strong, weak):
        off = await switch(helper.member, role, on=False)  # خاموش کردن چیزی به کسی نمی‌دهد
        if role is weak:
            assert (await switch(helper.member, off, on=True)).is_active
            continue
        with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
            await switch(helper.member, off, on=True)
        assert (await switch(tenant_a.owner, off, on=True)).is_active


async def test_the_change_needs_its_permission_a_live_member_and_a_known_role(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    clerk, role = manager(db, tenant_a, READ), new_role(db, tenant_a, READ)
    target = person(db, tenant_a)
    with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
        await give(clerk.member, target.membership_id, role)
    with raises_problem(ErrorCode.AUTH_FORBIDDEN):
        await create(clerk.member, READ)
    for foreign in (new_role(db, tenant_b, READ), uuid4()):
        with raises_problem(ErrorCode.MEMBER_ROLE_NOT_GRANTABLE):
            await give(tenant_a.owner, target.membership_id, foreign)
    with raises_problem(ErrorCode.RESOURCE_NOT_FOUND):
        await give(tenant_a.owner, person(db, tenant_b).membership_id, role)
    foreign_assignment = assign(db, tenant_b, person(db, tenant_b).membership_id, new_role(db, tenant_b, READ))
    with raises_problem(ErrorCode.RESOURCE_NOT_FOUND):
        await take(tenant_a.owner, foreign_assignment)
    with db.admin() as conn:
        conn.execute("UPDATE core.role SET is_active = false WHERE id = %s", (role,))
        conn.execute("UPDATE core.tenant_membership SET status = 'suspended' WHERE id = %s", (clerk.membership_id,))
    with raises_problem(ErrorCode.MEMBER_ROLE_NOT_GRANTABLE):
        await give(tenant_a.owner, target.membership_id, role)
    with raises_problem(ErrorCode.STATE_INVALID_TRANSITION):
        await give(tenant_a.owner, clerk.membership_id, new_role(db, tenant_a, READ))


# ---------------------------------------------------------------- چرخهٔ نقش


async def test_the_life_of_a_role_and_its_trace(db: Database, tenant_a: SeedTenant) -> None:
    """هر تغییر در درخواست بعدی عضو دیده می‌شود، هرچند کش گرم است؛ و هر کدام یک ردیف ممیزی و یک رویداد دارد."""
    member = person(db, tenant_a)
    role = await create(tenant_a.owner, READ, code="desk", description="میز")
    with raises_problem(ErrorCode.CONFLICT_DUPLICATE):
        await create(tenant_a.owner, READ, code="desk")
    assignment = await give(tenant_a.owner, member.membership_id, role.id)
    assert [await holds(member.member, code) for code in (READ, MANAGE)] == [True, False]
    role = await rewrite(tenant_a.owner, role, MANAGE)
    assert [await holds(member.member, code) for code in (READ, MANAGE)] == [False, True]
    with raises_problem(ErrorCode.CONCURRENCY_STALE):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await ROLES.update(uow, role.id, RolePatch(name="کهنه"), expected_version=1)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        off = await ROLES.update(
            uow, role.id, RolePatch(is_active=False, description=None), expected_version=role.row_version
        )
        assert (off.is_active, off.description) == (False, None)
    assert not await holds(member.member, MANAGE)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        on = await ROLES.update(uow, role.id, RolePatch(is_active=True), expected_version=off.row_version)
    assert await holds(member.member, MANAGE)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        await ROLES.delete(uow, role.id, expected_version=on.row_version)
    assert not await holds(member.member, MANAGE)
    [gone] = rows(db, "SELECT revoked_at, revoked_by FROM core.role_assignment WHERE id = %s", assignment)
    assert gone["revoked_by"] == tenant_a.owner.user_id

    log = rows(
        db,
        "SELECT action, resource_id, details FROM core.audit_log WHERE tenant_id = %s AND action LIKE 'core.role%%'"
        " ORDER BY seq",
        tenant_a.id,
    )
    assert [row["action"] for row in log] == [
        "core.role.created", "core.role_assignment.created", "core.role.permissions_set", "core.role.updated",
        "core.role.updated", "core.role.deleted",
    ]  # fmt: skip
    assert json.loads(log[2]["details"]) == {"added": [MANAGE], "removed": [READ]}
    assert json.loads(log[5]["details"]) == {"ended_role_assignment_ids": [str(assignment)]}
    events = rows(
        db,
        "SELECT payload FROM core.outbox_event WHERE tenant_id = %s AND event_type = 'core.authz.changed' ORDER BY seq",
        tenant_a.id,
    )
    assert [e["payload"]["scope"] for e in events] == ["role", "assignment", "role", "role", "role", "role"]


async def test_a_role_that_was_rolled_back_leaves_nothing_in_the_cache(db: Database, tenant_a: SeedTenant) -> None:
    """تراکنشی که نقش را عوض می‌کند، می‌خواند و برمی‌گردد نباید مجوز لغوشده را با همان نسخه به دیگران بدهد."""
    member = person(db, tenant_a)
    role = await create(tenant_a.owner, READ)
    await give(tenant_a.owner, member.membership_id, role.id)

    async def change_and_fail() -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            body = RolePermissionsIn(permissions=[MANAGE])
            await ROLES.set_permissions(uow, role.id, body, expected_version=role.row_version)
            await ROLES.effective_for_member(uow, member.membership_id)
            raise RuntimeError("برگرد")

    with pytest.raises(RuntimeError, match="برگرد"):
        await change_and_fail()
    renamed = "UPDATE core.role SET name = 'نام دیگر' WHERE id = %s"  # همان شمارهٔ نسخه، بی مجوز تازه
    with db.admin() as conn:
        conn.execute(renamed, (role.id,))
    assert [await holds(member.member, code) for code in (READ, MANAGE)] == [True, False]


@pytest.mark.fresh_db
async def test_the_cache_subscriber_drops_the_changed_role_and_no_other(
    db: Database, tenant_a: SeedTenant, db_router: DbRouter
) -> None:
    """آنچه نسخهٔ نقش هم نشانش نمی‌دهد (دست‌کاری دستی) با رویداد `core.authz.changed` می‌رود."""
    kept, changed = await create(tenant_a.owner, READ), await create(tenant_a.owner, "core.role.read")
    who = person(db, tenant_a)
    for role in (kept, changed):
        await give(tenant_a.owner, who.membership_id, role.id)
    assert await holds(who.member, "core.role.read")
    with db.admin() as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute("DELETE FROM core.role_permission WHERE role_id = ANY(%s)", ([kept.id, changed.id],))
    assert [await holds(who.member, code) for code in (READ, "core.role.read")] == [True, True]
    with db.admin() as conn:  # رویداد ساختن دو نقش را رسیده فرض کن و فقط دومی را دوباره بفرست
        conn.execute("DELETE FROM core.outbox_delivery WHERE subscriber <> 'core.authz.cache_invalidate'")
        conn.execute(
            "DELETE FROM core.outbox_delivery d USING core.outbox_event e WHERE e.id = d.event_id"
            " AND NOT e.payload -> 'ids' ? %s",
            (str(changed.id),),
        )
    relay = Relay(
        DeliveryStore(db_router.dispatcher, worker="relay-s06"),
        SubscriberRegistry({"core.authz.cache_invalidate": {"core.authz.changed": forget_changed_roles}}),
        TenantReader(),
        cell_id=db_router.cell_id,
    )
    [run] = await run_relay_once(relay)
    assert run.outcome is Outcome.SUCCEEDED
    assert [await holds(who.member, code) for code in (READ, "core.role.read")] == [True, False]


# ---------------------------------------------------------------- هم‌زمان


async def test_two_admins_taking_each_others_role_at_once(db: Database, tenant_a: SeedTenant) -> None:
    """قفل کسب‌وکار: دومی مجوزش را پس از COMMIT اولی دوباره می‌خواند و دیگر چیزی برای گرفتن ندارد."""
    for _ in range(4):
        pair = [person(db, tenant_a), person(db, tenant_a)]
        role = new_role(db, tenant_a, ASSIGN, READ)
        held = [assign(db, tenant_a, who.membership_id, role) for who in pair]

        async def step(n: int, pair: list[Person] = pair, held: list[UUID] = held) -> None:
            await take(pair[n].member, held[1 - n])

        found = await race(2, step)
        codes = [f.code for f in failures(found) if isinstance(f, ProblemError)]
        assert codes == [ErrorCode.ROLE_EXCEEDS_OWN_ACCESS], found
        left = rows(db, "SELECT 1 FROM core.role_assignment WHERE id = ANY(%s) AND revoked_at IS NULL", held)
        assert len(left) == 1


async def test_the_check_of_the_route_is_not_trusted_after_the_lock(db: Database, tenant_a: SeedTenant) -> None:
    """بررسی مسیر پیش از قفل است. نقشی که در این میان از کنشگر گرفته شده، در همان تراکنش هم دیگر چیزی نمی‌دهد."""
    helper, target = person(db, tenant_a), person(db, tenant_a)
    role = new_role(db, tenant_a, ASSIGN, READ)
    held = assign(db, tenant_a, helper.membership_id, role)
    with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
        async with unit_of_work(ctx_for(helper.member), TxMode.WRITE) as uow:
            await AUTHZ.require(uow, ASSIGN, ScopeRef())
            with db.admin() as conn:
                conn.execute(
                    "UPDATE core.role_assignment SET revoked_at = now(), revoked_by = %s WHERE id = %s",
                    (tenant_a.owner.user_id, held),
                )
            await ROLES.assign(
                uow, target.membership_id, RoleAssignmentIn.model_validate({"role_id": role, "scopes": None})
            )
    assert rows(db, "SELECT 1 FROM core.role_assignment WHERE membership_id = %s", target.membership_id) == []


async def test_a_role_grows_while_someone_is_giving_it_away(db: Database, tenant_a: SeedTenant) -> None:
    """مدیر کم‌دسترسی نقش کوچکی را می‌دهد و مالک همان لحظه آن را بزرگ می‌کند: یا پیش از بزرگ شدن داده شده یا رد می‌شود."""
    for _ in range(4):
        helper, target = manager(db, tenant_a, ASSIGN, READ), person(db, tenant_a)
        role = await create(tenant_a.owner, READ)

        async def step(n: int, helper: Person = helper, target: Person = target, role: RoleOut = role) -> object:
            if n:
                return await rewrite(tenant_a.owner, role, READ, "core.sod.manage")
            return await give(helper.member, target.membership_id, role.id)

        found = await race(2, step)
        log = rows(
            db,
            "SELECT action FROM core.audit_log WHERE tenant_id = %s AND (resource_id = %s OR resource_id = %s)"
            " ORDER BY seq",
            tenant_a.id,
            role.id,
            found[0] if isinstance(found[0], UUID) else role.id,
        )
        order = [row["action"] for row in log]
        if isinstance(found[0], UUID):
            assert order.index("core.role_assignment.created") < order.index("core.role.permissions_set")
        else:
            assert isinstance(found[0], ProblemError)
            assert found[0].code is ErrorCode.ROLE_EXCEEDS_OWN_ACCESS


async def test_the_last_owner_stays(db: Database, tenant_a: SeedTenant, db_router: DbRouter) -> None:
    """نه با گرفتن نقش مالک، نه با تعلیق، نه با دو مالک که هم‌زمان می‌روند."""
    owner = membership_of(db, tenant_a, tenant_a.owner.user_id)
    [held] = rows(db, "SELECT id FROM core.role_assignment WHERE membership_id = %s", owner)
    with raises_problem(ErrorCode.MEMBER_OWNER_PROTECTED):
        await take(tenant_a.owner, held["id"])
    second = person(db, tenant_a, owner=True)
    people = [(tenant_a.owner, owner), (second.member, second.membership_id)]

    async def leave(n: int) -> None:
        member, membership_id = people[n]
        async with unit_of_work(ctx_for(member), TxMode.WRITE) as uow:
            await MEMBERS.remove(uow, membership_id, expected_version=1)

    found = await race(2, leave)
    assert len(failures(found)) == 1, found
    owners = rows(
        db,
        "SELECT m.user_id FROM core.tenant_membership m WHERE m.tenant_id = %s AND m.is_owner AND m.status = 'active'",
        tenant_a.id,
    )
    assert len(owners) == 1
    survivor = Member(tenant_a.ref, owners[0]["user_id"])
    async with unit_of_work(ctx_for(survivor), TxMode.WRITE) as uow:
        await AUTHZ.require(uow, MANAGE, ScopeRef())


# ---------------------------------------------------------------- هزینه


async def test_a_permission_check_costs_one_statement_on_a_warm_cache(
    db: Database, tenant_a: SeedTenant, db_router: DbRouter
) -> None:
    """شمارش دستور، نه زمان: گرم یک، سرد سه (کاتالوگ، محافظ‌ها، مجوز نقش‌ها)؛ پرسش بعدی همان تراکنش هیچ."""
    who = person(db, tenant_a)
    for _ in range(3):
        assign(db, tenant_a, who.membership_id, new_role(db, tenant_a, READ))
    statements: list[str] = []

    def count(_conn: object, _cursor: object, statement: str, *_: object) -> None:
        statements.append(statement)

    async def cost(permission: str) -> int:
        async with unit_of_work(ctx_for(who.member), TxMode.READ) as uow:
            engine = (await uow.session.connection()).sync_connection
            event.listen(engine, "before_cursor_execute", count)
            statements.clear()
            for _ in range(5):
                await AUTHZ.holds(uow, permission)
            found = len(statements)
            event.remove(engine, "before_cursor_execute", count)
        return found

    AUTHZ_CACHE.clear()
    assert await cost(READ) == 4
    assert await cost(READ) == 1
    assert await cost(MANAGE) == 2  # بحرانی: مجوز نقش‌ها هر بار از پایگاه داده
    assert await cost(MANAGE) == 2


# ---------------------------------------------------------------- رد شدن هم رد می‌گذارد


def refusals(db: Database, tenant: SeedTenant) -> list[tuple[str, dict[str, Any]]]:
    found = rows(
        db,
        "SELECT action, company_id, details FROM core.audit_log WHERE tenant_id = %s AND outcome = 'denied'"
        " ORDER BY seq",
        tenant.id,
    )
    return [(r["action"], json.loads(r["details"]) | {"company_id": r["company_id"]}) for r in found]


async def test_every_refused_try_to_give_access_leaves_a_denied_row(db: Database, tenant_a: SeedTenant) -> None:
    """دست درازی به دسترسی درست همان چیزی است که ممیزی برایش هست؛ رد خود سرویس هم مثل رد مجوزسنج ثبت می‌شود."""
    here, target = tenant_a.company_id, person(db, tenant_a)
    small, big = new_role(db, tenant_a, READ), new_role(db, tenant_a, READ, "core.sod.manage")
    local = manager(db, tenant_a, ASSIGN, READ, company=[here])
    helper = manager(db, tenant_a, ASSIGN, READ, MANAGE)
    outsider = manager(db, tenant_a, "core.member.invite", READ)

    with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
        await give(local.member, target.membership_id, small)  # بی محدودیت، بیش از یک شرکت خودش
    with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
        await give(helper.member, target.membership_id, big, limits(company=[here]))
    with raises_problem(ErrorCode.MEMBER_ROLE_NOT_GRANTABLE):
        await give(helper.member, target.membership_id, role_id(db, tenant_a, "owner"))
    with raises_problem(ErrorCode.ROLE_SELF_ASSIGNMENT):
        await give(helper.member, helper.membership_id, small)
    with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
        await create(helper.member, READ, "core.sod.manage")
    with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
        async with unit_of_work(ctx_for(outsider.member), TxMode.WRITE) as uow:
            await ROLES.check_new_member(uow, [small])

    assert [(action, d["reason"], d.get("missing")) for action, d in refusals(db, tenant_a)] == [
        (ASSIGN, "core.role.exceeds_own_access", [ASSIGN]),
        (ASSIGN, "core.role.exceeds_own_access", ["core.sod.manage"]),
        (ASSIGN, "core.member.role_not_grantable", None),
        (ASSIGN, "core.role.self_assignment", None),
        (MANAGE, "core.role.exceeds_own_access", ["core.sod.manage"]),
        (ASSIGN, "core.role.exceeds_own_access", [ASSIGN]),
    ]
    found = [d for _, d in refusals(db, tenant_a)]
    assert [d.get("membership_id") for d in found[:4]] == [str(w.membership_id) for w in (target,) * 3 + (helper,)]
    assert [d["company_id"] for d in found] == [None, here, None, None, None, None]


# ---------------------------------------------------------------- دو بار یک نقش


async def test_the_same_role_is_not_given_twice(db: Database, tenant_a: SeedTenant) -> None:
    """دو ردیف برابر یعنی پس گرفتن یکی، دسترسی را نمی‌گیرد و مدیر نمی‌فهمد چرا."""
    who, role, here = person(db, tenant_a), new_role(db, tenant_a, READ), tenant_a.company_id
    soon, later = just_now() + timedelta(days=5), just_now() + timedelta(days=30)
    limited = limits(company=[here])
    await give(tenant_a.owner, who.membership_id, role, limited, valid_to=soon)
    with raises_problem(ErrorCode.ROLE_ALREADY_ASSIGNED):
        await give(tenant_a.owner, who.membership_id, role, limited, valid_to=soon)
    with raises_problem(ErrorCode.ROLE_ALREADY_ASSIGNED):
        await give(tenant_a.owner, who.membership_id, role, limited, valid_from=soon - timedelta(days=1), valid_to=soon)
    await give(tenant_a.owner, who.membership_id, role, limited, valid_from=soon, valid_to=later)  # تمدید
    everywhere = await give(tenant_a.owner, who.membership_id, role)  # دامنهٔ دیگر
    with raises_problem(ErrorCode.ROLE_ALREADY_ASSIGNED):
        await give(tenant_a.owner, who.membership_id, role, valid_to=later)
    await take(tenant_a.owner, everywhere)
    await give(tenant_a.owner, who.membership_id, role)

    twin = person(db, tenant_a)
    found = await race(3, lambda _: give(tenant_a.owner, twin.membership_id, role))
    assert [e.code for e in failures(found) if isinstance(e, ProblemError)] == [ErrorCode.ROLE_ALREADY_ASSIGNED] * 2


# ---------------------------------------------------------------- ارتقا هنگام کار


async def test_a_permission_that_came_with_an_upgrade_counts_at_once(db: Database, tenant_a: SeedTenant) -> None:
    """کاتالوگ این فرایند تا یک دقیقه از ارتقا بی‌خبر است. در این مدت مجوز تازه نه بی پوشش داده می‌شود و نه مالک
    را بند می‌آورد. مجوز کنارگذاشته‌شده به کسی چیزی نمی‌دهد و جلوی کسی را هم نمی‌گیرد."""
    fresh = "core.sod.manage"
    helper, target = manager(db, tenant_a, ASSIGN, READ), person(db, tenant_a)
    role = new_role(db, tenant_a, READ, fresh)

    async def behind() -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
            known = await load_catalog(uow)
        AUTHZ_CACHE.catalog = replace(known, permissions={c: p for c, p in known.permissions.items() if c != fresh})

    try:
        await behind()
        with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
            await give(helper.member, target.membership_id, role)
        AUTHZ_CACHE.clear()
        await behind()
        await give(tenant_a.owner, target.membership_id, role)
    finally:
        AUTHZ_CACHE.clear()


# ---------------------------------------------------------------- دامنهٔ ناشناس


@pytest.mark.parametrize("dimension", DIMENSIONS)
async def test_a_limit_to_something_that_does_not_exist_names_its_field(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, dimension: str
) -> None:
    """شناسهٔ ناشناس و شناسهٔ کسب‌وکار دیگر یک پاسخ دارند و صفحه می‌داند کدام فیلد نادرست است."""
    role, who = new_role(db, tenant_a, READ), person(db, tenant_a)
    place = {} if dimension == "company" else {"company": [tenant_a.company_id]}
    answers = []
    for value in (uuid4(), place_of(db, tenant_b, dimension)):
        with raises_problem(ErrorCode.VALIDATION_FAILED) as caught:
            await give(tenant_a.owner, who.membership_id, role, limits(**place, **{dimension: [value]}))
        answers.append([(e.pointer, e.code) for e in caught.value.errors or ()])
    assert answers == [[(f"/scopes/{dimension}_ids", ErrorCode.REFERENCE_NOT_FOUND)]] * 2
    assert rows(db, "SELECT 1 FROM core.role_assignment WHERE membership_id = %s", who.membership_id) == []
    await give(
        tenant_a.owner,
        who.membership_id,
        role,
        limits(**place, **{dimension: [place_of(db, tenant_a, dimension)]}),
    )


def place_of(db: Database, tenant: SeedTenant, dimension: str) -> UUID:
    """ردیفی واقعی در این بُعد. ماژول‌های صاحبشان هنوز سرویس ندارند، پس بی تریگر نوشته می‌شود."""
    if dimension in {"company", "branch"}:
        return tenant.company_id if dimension == "company" else tenant.branch_id
    base: dict[str, Any] = {"tenant_id": tenant.id, "code": "X1", "name": "آزمون"}
    here = {"company_id": tenant.company_id, "branch_id": tenant.branch_id}
    table, values = {
        "warehouse": ("inventory.warehouse", base | here | {"kind": "standard"}),
        "cash_box": ("treasury.cash_box", base | here),
        "pos_terminal": (
            "pos.terminal",
            base
            | here
            | {"status": "disabled"}
            | dict.fromkeys(("cash_box_id", "receipt_series_id", "walk_in_party_id"), uuid4()),
        ),
        "cost_center": ("ledger.dimension_value", base),
        "project": ("ledger.dimension_value", base),
    }[dimension]
    with db.admin() as conn:
        conn.execute("SET session_replication_role = replica")
        if table == "ledger.dimension_value":
            sql = (
                "INSERT INTO ledger.dimension_type (tenant_id, code, name, slot, kind)"
                " VALUES (%s, %s, 'آزمون', 1, 'system') RETURNING id"
            )
            kind = conn.execute(sql, (tenant.id, dimension)).fetchone()
            assert kind is not None
            values |= {"dimension_type_id": kind[0], "slot": 1}
        marks = ", ".join(["%s"] * len(values))
        row = conn.execute(
            f"INSERT INTO {table} ({', '.join(values)}) VALUES ({marks}) RETURNING id", tuple(values.values())
        ).fetchone()
    assert row is not None
    assert isinstance(row[0], UUID)
    return row[0]
