"""تفکیک وظیفه (INV-SOD-01 تا ۰۳؛ ۰۲ §۵.۴)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from tests.support.approvals import (
    Documents,
    approver_role,
    decide,
    holder,
    make_policy,
    owned_documents,
    step,
    subject,
    submit,
)
from tests.support.authz import DIMENSIONS, assign, new_role
from tests.support.database import Database
from tests.support.identity import Person, person
from tests.support.problems import raises_problem
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, ctx_for, just_now

from hesabketab.core.api import authz_sod
from hesabketab.core.api.authz_roles import RoleAssignmentIn, RolePatch, RolePermissionsIn, RoleService
from hesabketab.core.api.authz_sod import SodConflictOut, SodRuleIn, SodRuleOut, SodRulePatch, SodService
from hesabketab.core.api.identity_members import MemberService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, render_detail

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router", "real_authorizer")]
SOD = SodService()
ROLES = RoleService()
PAY, APPROVE = "core.numbering.reserve", "core.numbering.void"  # دو مجوز بی بُعد خطرناک، به‌جای «ثبت» و «تأیید» پرداخت


@pytest.fixture
def documents() -> Iterator[Documents]:
    with owned_documents() as found:
        yield found


async def make_rule(tenant: SeedTenant, **values: Any) -> SodRuleOut:
    static = {"kind": "static_conflict", "name": "پرداخت و تأیید", "permission_a": PAY, "permission_b": APPROVE}
    body = SodRuleIn.model_validate(values if values.get("kind") == "distinct_actor" else static | values)
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        return await SOD.create_rule(uow, body)


async def give(
    tenant: SeedTenant,
    who: Person,
    role: UUID,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
    **scopes: list[UUID],
) -> list[SodConflictOut]:
    limits = {f"{name}_ids": [str(i) for i in ids] for name, ids in scopes.items()}
    empty: dict[str, list[str]] = {f"{d}_ids": [] for d in DIMENSIONS}
    times = {"valid_from": since, "valid_to": until}
    body = RoleAssignmentIn.model_validate(
        {"role_id": role, "scopes": {**empty, **limits} if scopes else None, **times}
    )
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        return (await ROLES.assign(uow, who.membership_id, body)).warnings


async def found_conflicts(tenant: SeedTenant) -> list[tuple[UUID | None, str]]:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.READ) as uow:
        return [(c.membership_id, c.rule_code) for c in (await SOD.report(uow)).data]


def audits(db: Database, tenant: SeedTenant, action: str) -> list[dict[str, Any]]:
    return rows(db, "SELECT * FROM core.audit_log WHERE tenant_id = %s AND action = %s", tenant.id, action)


# ---------------------------------------------------------------- درخواست‌دهنده تأیید نمی‌کند


@pytest.mark.inv("INV-SOD-01")
async def test_inv_sod_01_the_requester_and_the_creator_do_not_decide(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    role = approver_role(db, tenant_a)
    requester, creator, judge = (holder(db, tenant_a, role) for _ in range(3))
    await make_policy(tenant_a, step(role))
    request_id = await submit(requester.member, subject(tenant_a, created_by=creator.user_id))
    for party in (requester, creator):
        for decision in ("approve", "reject"):
            with raises_problem(ErrorCode.SOD_VIOLATION):
                await decide(party.member, request_id, decision)
    assert {r["outcome"] for r in audits(db, tenant_a, "core.sod.violation")} == {"denied"}
    assert len(audits(db, tenant_a, "core.sod.violation")) == 4
    with db.connect("hk_app") as conn:  # همان قید در پایگاه داده، اگر کد برنامه اشتباه کند
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        with pytest.raises(psycopg.DatabaseError, match="HK_SOD_VIOLATION"):
            conn.execute(
                "INSERT INTO core.approval_decision (id, tenant_id, request_id, step_no, decided_by, decision)"
                " VALUES (uuidv7(), %s, %s, 1, %s, 'approve')",
                (tenant_a.id, request_id, creator.user_id),
            )
    assert (await decide(judge.member, request_id)).status == "approved"


@pytest.mark.inv("INV-SOD-01")
async def test_the_owner_is_no_exception_and_a_policy_can_allow_it(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    role = approver_role(db, tenant_a)
    judge = holder(db, tenant_a, role)
    alone = person(db, tenant_a, owner=True)
    assign(db, tenant_a, alone.membership_id, role)
    await make_policy(tenant_a, step(role), priority=1)
    request_id = await submit(alone.member, subject(tenant_a))
    with raises_problem(ErrorCode.SOD_VIOLATION):
        await decide(alone.member, request_id)
    # حساب دوم درخواست‌دهنده: اگر سازندهٔ سند ثبت شده باشد او هم رد می‌شود، وگرنه برنامه راهی برای شناختنش ندارد
    second = subject(tenant_a, created_by=judge.user_id)
    with raises_problem(ErrorCode.APPROVAL_NO_APPROVER):
        await submit(alone.member, second)
    await make_policy(tenant_a, step(role), priority=2, enforce_sod=False)
    request_id = await submit(alone.member, second)
    assert (await decide(alone.member, request_id)).status == "approved"


@pytest.mark.inv("INV-SOD-02")
async def test_inv_sod_02_one_person_decides_once(db: Database, tenant_a: SeedTenant, documents: Documents) -> None:
    role = approver_role(db, tenant_a)
    first, second, third = (holder(db, tenant_a, role) for _ in range(3))
    await make_policy(tenant_a, step(role, 2), step(role), priority=1)
    request_id = await submit(tenant_a.owner, subject(tenant_a))
    await decide(first.member, request_id)
    with raises_problem(ErrorCode.APPROVAL_DUPLICATE_APPROVER):
        await decide(first.member, request_id)  # حد نصاب ۲ یعنی دو نفر
    with raises_problem(ErrorCode.APPROVAL_DUPLICATE_APPROVER):
        await decide(first.member, request_id, "reject")
    await decide(second.member, request_id)
    with raises_problem(ErrorCode.APPROVAL_DUPLICATE_APPROVER):
        await decide(second.member, request_id, step_no=2)
    assert (await decide(third.member, request_id, step_no=2)).status == "approved"

    # بی `distinct_approvers` گام دیگر آزاد است، ولی در همان گام باز هم یک بار
    await make_policy(tenant_a, step(role, 2), step(role), priority=2, distinct_approvers=False)
    request_id = await submit(tenant_a.owner, subject(tenant_a))
    await decide(first.member, request_id)
    with raises_problem(ErrorCode.APPROVAL_DUPLICATE_APPROVER):
        await decide(first.member, request_id)
    await decide(second.member, request_id)
    assert (await decide(first.member, request_id, step_no=2)).status == "approved"


# ---------------------------------------------------------------- کنشگر متمایز


@pytest.mark.inv("INV-SOD-03")
async def test_inv_sod_03_whoever_did_the_first_action_does_not_do_the_second(
    db: Database, tenant_a: SeedTenant
) -> None:
    clerk, other, owner = person(db, tenant_a), person(db, tenant_a), tenant_a.owner
    code = "ledger.create_post"
    actions = {"subject_type": "ledger.journal", "action_a": "create", "action_b": "post"}

    async def post(actor: UUID, creator: UUID | None, company_id: UUID | None = None) -> None:
        async with unit_of_work(ctx_for(clerk.member), TxMode.WRITE) as uow:
            await SOD.check_actor(uow, code, actor=actor, previous_actor=creator, company_id=company_id)

    await post(clerk.user_id, clerk.user_id)  # قاعده‌ای ساخته نشده، پس محدودیتی هم نیست
    rule = await make_rule(tenant_a, kind="distinct_actor", code=code, name="سازنده ثبت نکند", **actions)
    with raises_problem(ErrorCode.SOD_VIOLATION) as caught:
        await post(clerk.user_id, clerk.user_id)
    # همین کد را هر دو قاعده می‌دهند: این‌جا چیزی برای «درخواست» یا «تأیید» نیست و پیام هم از آن حرف نمی‌زند
    for lang, words in (("fa", ("درخواست", "تأیید")), ("en", ("request", "approv"))):
        said = render_detail(caught.value.code, lang, caught.value.params)
        assert not [word for word in words if word in said.lower()], said
    [denied] = audits(db, tenant_a, "core.sod.violation")
    assert (denied["outcome"], json.loads(denied["details"])["rule_id"]) == ("denied", str(rule.id))
    await post(other.user_id, clerk.user_id)
    await post(clerk.user_id, None)
    with raises_problem(ErrorCode.SOD_VIOLATION):
        await post(owner.user_id, owner.user_id)

    async def change(expected: int, **values: Any) -> None:
        async with unit_of_work(ctx_for(owner), TxMode.WRITE) as uow:
            await SOD.update_rule(uow, rule.id, SodRulePatch(**values), expected_version=expected)

    await change(1, exempt_owner=True)
    await post(owner.user_id, owner.user_id)
    assert len(audits(db, tenant_a, "core.sod.exempted")) == 1
    with raises_problem(ErrorCode.SOD_VIOLATION):
        await post(clerk.user_id, clerk.user_id)
    await change(2, enforcement="warn")
    await post(clerk.user_id, clerk.user_id)
    assert [a["outcome"] for a in audits(db, tenant_a, "core.sod.warned")] == ["success"]
    await change(3, enforcement="block", is_active=False)
    await post(clerk.user_id, clerk.user_id)


@pytest.mark.inv("INV-SOD-03")
async def test_a_rule_of_one_company_binds_only_there(db: Database, tenant_a: SeedTenant) -> None:
    clerk = person(db, tenant_a)
    await make_rule(
        tenant_a, kind="distinct_actor", code="ledger.create_post", name="در این شرکت", subject_type="ledger.journal",
        action_a="create", action_b="post", company_id=tenant_a.company_id,
    )  # fmt: skip
    async with unit_of_work(ctx_for(clerk.member), TxMode.WRITE) as uow:
        same = {"actor": clerk.user_id, "previous_actor": clerk.user_id}
        await SOD.check_actor(uow, "ledger.create_post", **same, company_id=uuid4())
        for company_id in (tenant_a.company_id, None):  # شرکت ناشناخته محدودیت را برنمی‌دارد
            with raises_problem(ErrorCode.SOD_VIOLATION):
                await SOD.check_actor(uow, "ledger.create_post", **same, company_id=company_id)


# ---------------------------------------------------------------- ترکیب ممنوع


@pytest.mark.inv("INV-SOD-03")
async def test_inv_sod_03_a_forbidden_pair_is_not_given(db: Database, tenant_a: SeedTenant) -> None:
    payer, approver = new_role(db, tenant_a, PAY), new_role(db, tenant_a, APPROVE)
    clerk = person(db, tenant_a)
    rule = await make_rule(tenant_a, code="pay_approve")
    assert await give(tenant_a, clerk, payer) == []
    with raises_problem(ErrorCode.SOD_CONFLICT) as caught:
        await give(tenant_a, clerk, approver)
    assert caught.value.params == {"rule": rule.name}
    held = rows(db, "SELECT 1 FROM core.role_assignment WHERE membership_id = %s", clerk.membership_id)
    assert len(held) == 1  # تراکنش برگشته است

    # همان ترکیب از راه عوض کردن مجوزهای نقش، و از راه روشن کردن نقش خاموش
    async def set_role(role: UUID, version: int, *permissions: str) -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await ROLES.set_permissions(
                uow, role, RolePermissionsIn(permissions=list(permissions)), expected_version=version
            )

    with raises_problem(ErrorCode.SOD_CONFLICT):
        await set_role(payer, 1, PAY, APPROVE)
    await set_role(approver, 1, APPROVE)
    sleeping = new_role(db, tenant_a, APPROVE)
    with db.admin() as conn:
        conn.execute("UPDATE core.role SET is_active = false WHERE id = %s", (sleeping,))
    assign(db, tenant_a, clerk.membership_id, sleeping)
    version = rows(db, "SELECT row_version FROM core.role WHERE id = %s", sleeping)[0]["row_version"]
    with raises_problem(ErrorCode.SOD_CONFLICT):
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await ROLES.update(uow, sleeping, RolePatch(is_active=True), expected_version=version)
    assert await found_conflicts(tenant_a) == [(owner_membership(db, tenant_a), "pay_approve")]


def owner_membership(db: Database, tenant: SeedTenant) -> UUID:
    sql = "SELECT id FROM core.tenant_membership WHERE tenant_id = %s AND user_id = %s"
    found: UUID = rows(db, sql, tenant.id, tenant.owner.user_id)[0]["id"]
    return found


@pytest.mark.inv("INV-SOD-03")
async def test_a_warning_rule_says_so_and_lets_it_pass(
    db: Database, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    both = new_role(db, tenant_a, PAY, APPROVE)
    clerk = person(db, tenant_a)
    await make_rule(tenant_a, code="pay_approve", enforcement="warn", exempt_owner=True)
    [warning] = await give(tenant_a, clerk, both)
    assert (warning.membership_id, warning.rule_code, warning.enforcement) == (
        clerk.membership_id,
        "pay_approve",
        "warn",
    )
    [audit] = audits(db, tenant_a, "core.role_assignment.created")
    assert json.loads(audit["details"])["sod_warnings"] == ["pay_approve"]
    assert await found_conflicts(tenant_a) == [(clerk.membership_id, "pay_approve")]  # مالک معاف است
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
        assert not (await SOD.report(uow)).truncated
        monkeypatch.setattr(authz_sod, "MAX_CONFLICTS", 0)
        assert (await SOD.report(uow)).model_dump() == {"data": [], "truncated": True}  # کوتاه‌شده خودش می‌گوید
    # ترکیبی که از پیش بوده جلوی کار دیگری را نمی‌گیرد
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        [found] = rows(db, "SELECT id, row_version FROM core.sod_rule WHERE tenant_id = %s", tenant_a.id)
        await SOD.update_rule(
            uow, found["id"], SodRulePatch(enforcement="block"), expected_version=found["row_version"]
        )
    assert await give(tenant_a, clerk, new_role(db, tenant_a, "core.role.read")) == []


@pytest.mark.inv("INV-SOD-03")
async def test_a_rule_of_one_company_counts_what_reaches_that_company(db: Database, tenant_a: SeedTenant) -> None:
    read, decide_ = "core.approval.request.read", "core.approval.request.decide"  # هر دو بُعد شرکت دارند
    here, elsewhere = tenant_a.company_id, uuid4()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.company (id, tenant_id, code, name, legal_name) VALUES (%s, %s, 'two', 'دوم', 'دوم')",
            (elsewhere, tenant_a.id),
        )
    await make_rule(tenant_a, code="see_decide", permission_a=read, permission_b=decide_, company_id=here)
    reader, judge = new_role(db, tenant_a, read), new_role(db, tenant_a, decide_)
    clerk, guest = person(db, tenant_a), person(db, tenant_a)
    await give(tenant_a, clerk, reader, company=[here])
    assert await give(tenant_a, clerk, judge, company=[elsewhere]) == []
    with raises_problem(ErrorCode.SOD_CONFLICT):
        await give(tenant_a, clerk, judge, company=[here, elsewhere])
    await give(tenant_a, guest, reader)  # بی محدودیت، پس به این شرکت هم می‌رسد
    with raises_problem(ErrorCode.SOD_CONFLICT):
        await give(tenant_a, guest, judge, company=[here])


@pytest.mark.inv("INV-SOD-03")
async def test_two_roles_that_never_meet_are_no_conflict(db: Database, tenant_a: SeedTenant) -> None:
    """تحویل کار: نقش نخست تا روزی اعتبار دارد و نقش دوم از همان روز آغاز می‌شود. یک نفر هیچ لحظه‌ای هر دو را ندارد."""
    payer, approver = new_role(db, tenant_a, PAY), new_role(db, tenant_a, APPROVE)
    clerk, change = person(db, tenant_a), just_now() + timedelta(days=10)
    await make_rule(tenant_a, code="pay_approve")
    await give(tenant_a, clerk, payer, until=change)
    with raises_problem(ErrorCode.SOD_CONFLICT):
        await give(tenant_a, clerk, approver, since=change - timedelta(seconds=1))
    assert await give(tenant_a, clerk, approver, since=change) == []
    assert (clerk.membership_id, "pay_approve") not in await found_conflicts(tenant_a)


# ---------------------------------------------------------------- مالکیت


async def ownership(tenant: SeedTenant, db: Database, by: Person, who: Person, action: str) -> None:
    version = rows(db, "SELECT row_version FROM core.tenant_membership WHERE id = %s", who.membership_id)[0]
    async with unit_of_work(ctx_for(by.member), TxMode.WRITE) as uow:
        await getattr(MemberService(), action)(uow, who.membership_id, expected_version=version["row_version"])


def noted(db: Database, tenant: SeedTenant, action: str) -> list[Any]:
    return [json.loads(row["details"]).get("sod_warnings") for row in audits(db, tenant, action)]


@pytest.mark.inv("INV-SOD-03")
async def test_inv_sod_03_the_end_of_ownership_does_not_leave_a_forbidden_pair(
    db: Database, tenant_a: SeedTenant
) -> None:
    """مالک از قاعده معاف است. وقتی دیگر مالک نیست، دو نقشی که از پیش داشته ترکیب ممنوع می‌سازند."""
    await make_rule(tenant_a, code="pay_approve", exempt_owner=True)
    boss, partner, heir = (person(db, tenant_a, owner=True) for _ in range(3))
    heir = person(db, tenant_a)
    both = new_role(db, tenant_a, PAY, APPROVE)
    held = assign(db, tenant_a, partner.membership_id, both)
    assign(db, tenant_a, boss.membership_id, both)
    assert await found_conflicts(tenant_a) == []

    with raises_problem(ErrorCode.SOD_CONFLICT):
        await ownership(tenant_a, db, boss, partner, "revoke_ownership")
    with raises_problem(ErrorCode.SOD_CONFLICT):  # کسی که مالکیتش را می‌بخشد هم
        await ownership(tenant_a, db, boss, heir, "transfer_ownership")
    owners = "SELECT count(*) AS n FROM core.tenant_membership WHERE tenant_id = %s AND is_owner"
    assert rows(db, owners, tenant_a.id)[0]["n"] == 4  # مالک نخست، boss، partner و یکی که کاری ندارد
    async with unit_of_work(ctx_for(boss.member), TxMode.WRITE) as uow:
        await ROLES.unassign(uow, held)
    await ownership(tenant_a, db, boss, partner, "revoke_ownership")
    assert noted(db, tenant_a, "core.member.ownership_revoked") == [None]


@pytest.mark.inv("INV-SOD-03")
async def test_a_new_owner_breaks_every_pair_and_the_audit_says_so(db: Database, tenant_a: SeedTenant) -> None:
    """مالک همهٔ مجوزها را دارد (INV-IAM-07). اگر قاعده جلویش را می‌گرفت، کسب‌وکار دیگر هرگز مالک تازه نداشت؛ پس می‌شود،
    ولی ممیزی و فهرست تضادها آن را نشان می‌دهند. بستن دسترسی مالک هم هرگز به قاعده گیر نمی‌کند."""
    await make_rule(tenant_a, code="pay_approve")
    boss, heir, next_heir = person(db, tenant_a, owner=True), person(db, tenant_a), person(db, tenant_a)
    await ownership(tenant_a, db, boss, heir, "grant_ownership")
    assert noted(db, tenant_a, "core.member.ownership_granted") == [["pay_approve"]]
    assert (heir.membership_id, "pay_approve") in await found_conflicts(tenant_a)
    await ownership(tenant_a, db, boss, next_heir, "transfer_ownership")
    assert noted(db, tenant_a, "core.member.ownership_granted") == [["pay_approve"], ["pay_approve"]]
    assert (boss.membership_id, "pay_approve") not in await found_conflicts(tenant_a)

    async with unit_of_work(ctx_for(heir.member), TxMode.WRITE) as uow:
        [rule] = rows(db, "SELECT id, row_version FROM core.sod_rule WHERE tenant_id = %s", tenant_a.id)
        await SOD.update_rule(uow, rule["id"], SodRulePatch(exempt_owner=True), expected_version=rule["row_version"])
    assign(db, tenant_a, next_heir.membership_id, new_role(db, tenant_a, PAY, APPROVE))
    await ownership(tenant_a, db, heir, next_heir, "suspend")
    assert noted(db, tenant_a, "core.member.suspended") == [["pay_approve"]]
