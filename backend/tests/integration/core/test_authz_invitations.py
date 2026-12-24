"""تفکیک وظیفه و دسترسی در دعوت: هنگام دعوت و دوباره هنگام پذیرش، چون میان این دو چیزها عوض می‌شوند (۰۲ §۵.۲، §۵.۳)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from tests.support.authz import assign, new_role
from tests.support.database import Database
from tests.support.identity import (
    IdentityApp,
    execute,
    invite,
    join,
    person,
    sign_in,
    signing_in,
    status_of,
    unlimited,
    value,
)
from tests.support.runtime import rows
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant, ctx_for, fake_mobile

from hesabketab.core.api.authz_sod import SodRuleIn, SodService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router", "real_authorizer")]
WRITES, CHECKS = "core.numbering.reserve", "core.numbering.void"


async def forbid(tenant: SeedTenant, **values: Any) -> None:
    pair = {"kind": "static_conflict", "name": "دو کار یک نفر", "permission_a": WRITES, "permission_b": CHECKS}
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        await SodService().create_rule(uow, SodRuleIn.model_validate(pair | values))


def joined(db: Database, tenant: SeedTenant) -> dict[str, Any]:
    [row] = rows(
        db, "SELECT details FROM core.audit_log WHERE tenant_id = %s AND action = 'core.member.joined'", tenant.id
    )
    details: dict[str, Any] = json.loads(row["details"])
    return details


@pytest.mark.inv("INV-SOD-03")
async def test_inv_sod_03_an_invitation_with_two_roles_that_a_rule_keeps_apart(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    boss, phone = person(db, tenant_a, owner=True), fake_mobile()
    pair = [str(new_role(db, tenant_a, code, name=code)) for code in (WRITES, CHECKS)]
    await forbid(tenant_a, code="desk")
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        refused = await invite(admin, phone, role_ids=pair)
        assert (refused.status_code, refused.json()["code"]) == (409, "core.sod.conflict")
        both = str(new_role(db, tenant_a, WRITES, CHECKS))  # یک نقش هم می‌تواند هر دو را داشته باشد
        assert (await invite(admin, phone, role_ids=[both])).json()["code"] == "core.sod.conflict"
        count = "SELECT count(*) FROM core.tenant_membership WHERE tenant_id = %s AND status = 'invited'"
        assert value(db, count, tenant_a.id) == 0
        assert (await invite(admin, phone, role_ids=pair[:1])).status_code == 201

        execute(db, "UPDATE core.sod_rule SET enforcement = 'warn' WHERE tenant_id = %s", tenant_a.id)
        warned = await invite(admin, phone, role_ids=pair)
        assert (warned.status_code, [w["rule_code"] for w in warned.json()["warnings"]]) == (201, ["desk"])
        _, entered = await join(app, tenant_a, phone)
        assert entered.status_code == 200, entered.text
    assert len(joined(db, tenant_a)["role_assignment_ids"]) == 2


@pytest.mark.inv("INV-SOD-03")
async def test_inv_sod_03_a_rule_made_after_the_invitation_counts_at_the_acceptance(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """عضو وارد می‌شود ولی هیچ‌یک از دو نقش را نمی‌گیرد؛ ممیزی نقش‌های نداده را نام می‌برد."""
    boss, phone = person(db, tenant_a, owner=True), fake_mobile()
    pair = [str(new_role(db, tenant_a, code)) for code in (WRITES, CHECKS)]
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        invited = await invite(admin, phone, role_ids=pair)
        assert (invited.status_code, invited.json()["warnings"]) == (201, [])
        await forbid(tenant_a)
        guest, entered = await join(app, tenant_a, phone)
        assert entered.status_code == 200, entered.text
        member = invited.json()["membership_id"]
        assert status_of(db, member) == "active"
        mine = (await guest.get(f"/core/members/{member}/effective-permissions")).json()
        assert (mine["assignments"], mine["permissions"]) == ([], [])
    assert joined(db, tenant_a)["withheld_role_ids"] == sorted(pair)


async def test_an_invitation_gives_nothing_its_author_could_not_give_today(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """پس از دعوت، یک نقش خاموش و دسترسی دعوت‌کننده کم شد. آنچه هنوز می‌تواند بدهد می‌رسد و بقیه نه."""
    helper, phone = person(db, tenant_a), fake_mobile()
    read, reserve, void = (new_role(db, tenant_a, c) for c in ("core.member.read", WRITES, CHECKS))
    manage = new_role(db, tenant_a, "core.member.invite", "core.role.assign", "core.member.read", CHECKS)
    assign(db, tenant_a, helper.membership_id, manage)
    lent = assign(db, tenant_a, helper.membership_id, reserve)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, helper)
        strange = await invite(browser, phone, role_ids=[str(new_role(db, tenant_a, "core.sod.manage"))])
        assert (strange.status_code, strange.json()["code"]) == (403, "core.role.exceeds_own_access")
        invited = await invite(browser, phone, role_ids=[str(read), str(reserve), str(void)])
        assert invited.status_code == 201, invited.text
        stop = "UPDATE core.role_assignment SET revoked_at = now(), revoked_by = granted_by WHERE id = %s"
        execute(db, stop, lent)
        execute(db, "UPDATE core.role SET is_active = false WHERE id = %s", void)
        await enters_with(app, db, tenant_a, phone, given=["core.member.read"])
    assert joined(db, tenant_a)["withheld_role_ids"] == sorted(str(role) for role in (reserve, void))


async def enters_with(app: IdentityApp, db: Database, tenant: SeedTenant, phone: str, *, given: list[str]) -> None:
    guest, entered = await join(app, tenant, phone)
    assert entered.status_code == 200, entered.text
    details = joined(db, tenant)
    member = value(
        db, "SELECT membership_id FROM core.role_assignment WHERE id = %s", details["role_assignment_ids"][0]
    )
    mine = (await guest.get(f"/core/members/{member}/effective-permissions")).json()
    assert [p["permission"] for p in mine["permissions"]] == given
