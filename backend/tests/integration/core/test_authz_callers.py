"""چه کسی و با چه گواهی‌ای به درخواست تأیید دست می‌زند (ADR 0016 §۱، §۶ و §۷): کلید API، نشست پشتیبانی، مدیر یک شرکت و
حساب سرویسی که کلیدش را خود تأییدکننده ساخته است.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from tests.support.approvals import (
    APPROVALS,
    APPROVER,
    POLICIES,
    SUBJECT,
    Documents,
    add_company,
    approver_role,
    decide,
    holder,
    make_policy,
    owned_documents,
    read_request,
    step,
    subject,
    submit,
)
from tests.support.authz import new_role
from tests.support.database import Database
from tests.support.identity import Browser, IdentityApp, NativeApp, Person, sign_in, signing_in, unlimited
from tests.support.problems import raises_problem
from tests.support.runtime import rows
from tests.support.sms import FakeSms
from tests.support.tenants import Member, SeedTenant, ctx_for, just_now, open_support_session

from hesabketab.core.api.approvals_policies import ApprovalPolicyIn, ApprovalPolicyOut, ApprovalPolicyPatch
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.http.openapi import api_routes
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router", "real_authorizer")]
READ, DECIDE, MANAGE = (*APPROVER, "core.approval.policy.manage")
KEYS, MEMBER_READ = "core.api_key.manage", "core.member.read"
FORBIDDEN = (403, "core.auth.forbidden")


@pytest.fixture
async def app(
    app_settings: Settings, fake_sms: FakeSms, db_router: DbRouter, real_authorizer: None
) -> AsyncIterator[IdentityApp]:
    async with signing_in(unlimited(app_settings), fake_sms) as running:
        yield running


@pytest.fixture
def documents() -> Iterator[Documents]:
    with owned_documents() as found:
        yield found


def answer(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json().get("code", "") if response.content else ""


def headers(version: int | None = None) -> dict[str, str]:
    return {"Idempotency-Key": str(uuid4())} | ({} if version is None else {"If-Match": f'"{version}"'})


def in_a_month() -> str:
    return (just_now() + timedelta(days=30)).isoformat()


async def key_client(app: IdentityApp, tenant: SeedTenant, browser: Browser, *permissions: str) -> NativeApp:
    """برنامهٔ بیرونی با کلیدی که صاحب نشست `browser` برای خودش ساخته است."""
    body = {"name": "کلید", "permissions": list(permissions), "expires_at": in_a_month()}
    made = await browser.post("/core/api-keys", body, headers=headers())
    assert made.status_code == 201, made.text
    client = await app.native(tenant.ref)
    client.token = made.json()["api_key"]
    return client


# ---------------------------------------------------------------- کلید و پشتیبان


@pytest.mark.inv("INV-AUTHZ-04")
async def test_a_key_that_may_not_see_requests_does_not_cancel_one(
    app: IdentityApp, db: Database, tenant_a: SeedTenant
) -> None:
    """کلید فقط کم می‌کند، برای درخواست خود صاحبش هم. وگرنه کلید «خواندن اعضا» سند منتظر او را به پیش‌نویس برمی‌گرداند."""
    with owned_documents() as documents:  # پس از ساختن برنامه، که درگاه‌ها را از نو می‌بندد
        role = approver_role(db, tenant_a)
        holder(db, tenant_a, role)
        await make_policy(tenant_a, step(role))
        clerk = holder(db, tenant_a, new_role(db, tenant_a, MEMBER_READ, READ, KEYS))
        waiting = await submit(clerk.member, subject(tenant_a))
        browser = await sign_in(app, tenant_a, clerk)
        path, body = f"/core/approval-requests/{waiting}/cancel", {"reason": "اشتباه بود"}

        narrow = await key_client(app, tenant_a, browser, MEMBER_READ)
        refused = await narrow.post(path, body, headers=headers())
        assert answer(refused) == FORBIDDEN, refused.text
        assert (await read_request(clerk.member, waiting)).status == "pending"
        assert documents.closed == []

        reader = await key_client(app, tenant_a, browser, READ)
        done = await reader.post(path, body, headers=headers())
        assert (done.status_code, done.json()["status"]) == (200, "cancelled")


@pytest.mark.inv("INV-AUTHZ-04")
@pytest.mark.parametrize(
    ("mode", "code"), [("read_only", ErrorCode.TENANT_READ_ONLY), ("read_write", ErrorCode.AUTH_FORBIDDEN)]
)
async def test_a_support_session_does_not_cancel_for_the_requester(
    db: Database, tenant_a: SeedTenant, documents: Documents, mode: str, code: ErrorCode
) -> None:
    """پشتیبان به‌جای درخواست‌دهنده هم درخواستش را نمی‌بندد؛ کاتالوگ هیچ کار تأییدی را برای پشتیبان باز نگذاشته است."""
    role = approver_role(db, tenant_a)
    holder(db, tenant_a, role)
    await make_policy(tenant_a, step(role))
    waiting = await submit(tenant_a.owner, subject(tenant_a))
    support = open_support_session(db, tenant_a, mode, target=tenant_a.owner.user_id)
    with raises_problem(code):
        async with unit_of_work(ctx_for(tenant_a.owner, impersonation=support), TxMode.WRITE) as uow:
            await APPROVALS.cancel(uow, waiting, "پشتیبان")
    assert (await read_request(tenant_a.owner, waiting)).status == "pending"
    assert documents.closed == []


OWN_ID = "own"
PEOPLE_ONLY = "core.auth.forbidden"
# مسیرهای `permission=None`: بدنهٔ درست و پاسخ به کلیدی که فقط یک مجوز بی‌ربط دارد. `None` یعنی پاسخ موفق.
ANSWERS_TO_A_KEY: dict[str, tuple[object, str | None]] = {
    # چیزی از دادهٔ کسب‌وکار نمی‌دهند
    "system_version_get": (None, None),
    "meta_client_config": (None, None),
    "core_me_get": (None, None),  # نام صاحب کلید و کسب‌وکار؛ شماره و نشست‌ها را نه (INV-IAM-10)
    "core_me_company_list": (None, None),  # فهرست خالی: خواندن اعضا کار هیچ شرکتی نیست
    "core_me_branch_list": (None, None),
    # حساب شخصی صاحب کلید
    "core_auth_pin_login": (
        {"membership_id": OWN_ID, "pin": "2580"},
        "core.auth.unauthenticated",
    ),  # توکن دستگاه می‌خواهد
    "core_auth_logout": (None, PEOPLE_ONLY),
    "core_auth_logout_all": (None, PEOPLE_ONLY),
    "core_auth_switch_tenant": ({"tenant_id": str(uuid4())}, PEOPLE_ONLY),
    "core_auth_password_change": ({"old_password": "x" * 12, "new_password": "y" * 12}, PEOPLE_ONLY),
    "core_auth_totp_enroll": ({}, PEOPLE_ONLY),
    "core_auth_totp_confirm": ({"code": "123456"}, PEOPLE_ONLY),
    "core_auth_totp_disable": (None, PEOPLE_ONLY),
    "core_auth_recovery_codes": (None, PEOPLE_ONLY),
    "core_me_update": ({"display_name": "نام تازه"}, PEOPLE_ONLY),
    "core_me_tenant_list": (None, PEOPLE_ONLY),
    "core_me_session_list": (None, PEOPLE_ONLY),
    "core_me_session_delete": (None, PEOPLE_ONLY),
    "core_me_security_event_list": (None, PEOPLE_ONLY),
    "core_member_invitation_accept": ({"token": "a" * 43}, PEOPLE_ONLY),
    "core_member_pin_set": ({"pin": "2580"}, PEOPLE_ONLY),
    # مجوز را خود سرویس می‌سنجد
    "core_member_permissions_get": (None, PEOPLE_ONLY),
    "core_approval_request_cancel": ({"reason": "اشتباه بود"}, PEOPLE_ONLY),
    "core_event_stream": (None, PEOPLE_ONLY),
    "core_setting_update": ({"level": "tenant", "value": "en-US"}, PEOPLE_ONLY),
    "core_setting_delete": (None, PEOPLE_ONLY),
}


@pytest.mark.inv("INV-AUTHZ-04")
async def test_what_a_narrow_key_gets_from_the_routes_without_a_permission(
    app: IdentityApp, db: Database, tenant_a: SeedTenant
) -> None:
    """مسیر `permission=None` را خود سرویس می‌سنجد. مسیر تازه تا این‌جا نوشته نشود رد نمی‌شود: کلیدی که فقط یک مجوز
    بی‌ربط دارد نباید از هیچ‌کدامشان کاری یا داده‌ای بگیرد."""
    with owned_documents():
        role = approver_role(db, tenant_a)
        holder(db, tenant_a, role)
        await make_policy(tenant_a, step(role))
        who = holder(db, tenant_a, new_role(db, tenant_a, MEMBER_READ, KEYS))
        waiting = await submit(who.member, subject(tenant_a))
        key = await key_client(app, tenant_a, await sign_in(app, tenant_a, who), MEMBER_READ)
        ids = {"membership_id": who.membership_id, "request_id": waiting}
        found: dict[str, str | None] = {}
        for route, policy in api_routes(app.asgi):
            name = str(route.operation_id)
            if policy is None or policy.permission is not None or policy.public:
                continue
            assert name in ANSWERS_TO_A_KEY, f"{name}: say here what a key without its permission gets"
            [method], body = route.methods, ANSWERS_TO_A_KEY[name][0]
            if isinstance(body, dict):
                body = {field: str(who.membership_id) if text == OWN_ID else text for field, text in body.items()}
            path = address(route.path, ids) + ("?level=tenant" if name == "core_setting_delete" else "")
            response = await key.call(method, path, body, headers=headers(1))
            found[name] = None if response.is_success else response.json()["code"]
            if response.is_success and "data" in response.json():
                assert response.json()["data"] == [], name
        assert found == {name: code for name, (_, code) in ANSWERS_TO_A_KEY.items()}
        assert (await read_request(tenant_a.owner, waiting)).status == "pending"


def address(path: str, ids: dict[str, UUID]) -> str:
    """نشانی همین مسیر با شناسه‌های خود صاحب کلید؛ جایی که مال او نیست شناسه‌ای که وجود ندارد."""
    own = ids["membership_id"] if "/members/" in path else ids["request_id"]
    query = "?topics=notification" if path.endswith("/events/stream") else ""
    return path.removeprefix("/api/v1").format(id=own, key="core.locale") + query


# ---------------------------------------------------------------- مدیر سیاست یک شرکت


@pytest.mark.inv("INV-SOD-01")
async def test_the_manager_of_one_company_does_not_outrank_the_policy_of_the_workspace(
    db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    """سیاست شرکت با تقدم بالاتر، سیاست همهٔ کسب‌وکار را برای آن شرکت خاموش می‌کرد و مدیرش سند خودش را تأیید می‌کرد."""
    here = [tenant_a.company_id]
    boss = holder(db, tenant_a, approver_role(db, tenant_a))
    local = holder(db, tenant_a, new_role(db, tenant_a, MANAGE, READ, DECIDE), company=here)
    main = await make_policy(tenant_a, step(boss), name="همهٔ شرکت‌ها", priority=100)

    def policy(priority: int, **values: Any) -> ApprovalPolicyIn:
        body = {"subject_type": SUBJECT, "name": "خودم", "steps": [step(local)], "company_id": str(here[0])}
        return ApprovalPolicyIn.model_validate(body | {"priority": priority} | values)

    async def create(by: Member, body: ApprovalPolicyIn) -> ApprovalPolicyOut:
        async with unit_of_work(ctx_for(by), TxMode.WRITE) as uow:
            return await POLICIES.create(uow, body)

    async def patch(found: ApprovalPolicyOut, **values: Any) -> ApprovalPolicyOut:
        async with unit_of_work(ctx_for(local.member), TxMode.WRITE) as uow:
            body = ApprovalPolicyPatch.model_validate(values)
            return await POLICIES.update(uow, found.id, body, expected_version=found.row_version)

    # تقدم برابر هم جلو می‌زند، چون سیاست خود شرکت پیش است؛ مبلغ جدا هم راه فرار نیست
    for refused in (policy(9_000), policy(100), policy(100, min_amount="5"), policy(1, enforce_sod=False)):
        with raises_problem(ErrorCode.APPROVAL_POLICY_EXCEEDS_SCOPE):
            await create(local.member, refused)
    own = await create(local.member, policy(99))
    for change in ({"priority": 100}, {"enforce_sod": False}):
        with raises_problem(ErrorCode.APPROVAL_POLICY_EXCEEDS_SCOPE):
            await patch(own, **change)
    denied = [
        json.loads(row["details"])
        for row in rows(
            db,
            "SELECT details FROM core.audit_log WHERE tenant_id = %s AND action = %s AND outcome = 'denied'"
            " ORDER BY seq",
            tenant_a.id,
            MANAGE,
        )
    ]
    assert [row["reason"] for row in denied] == [
        "priority",
        "priority",
        "priority",
        "enforce_sod",
        "priority",
        "enforce_sod",
    ]

    waiting = await submit(local.member, subject(tenant_a, "9000000000"))
    assert [s.user_id for s in (await read_request(tenant_a.owner, waiting)).steps] == [boss.user_id]
    with raises_problem(ErrorCode.SOD_VIOLATION):
        await decide(local.member, waiting)

    # خاموش کردن و کم کردن همیشه ممکن است، و مالک همان سیاست را می‌سازد
    assert (await patch(await patch(own, priority=5), is_active=False)).is_active is False
    strong = await create(tenant_a.owner, policy(9_000, enforce_sod=False))
    renamed = await patch(strong, name="نام تازه", is_active=False)
    with raises_problem(ErrorCode.APPROVAL_POLICY_EXCEEDS_SCOPE):
        await patch(renamed, is_active=True)  # روشن کردن همان جلو زدن است
    assert main.priority == 100


async def test_a_company_policy_is_free_where_the_workspace_has_none(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, documents: Documents
) -> None:
    """سیاست خاموش، سیاست نوع دیگر، سیاست شرکت دیگر و سیاست کسب‌وکار دیگر جلوی مدیر یک شرکت را نمی‌گیرند."""
    here, other = tenant_a.company_id, add_company(db, tenant_a)
    local = holder(db, tenant_a, new_role(db, tenant_a, MANAGE, READ), company=[here])
    judge = holder(db, tenant_a, approver_role(db, tenant_a))
    judge_b = holder(db, tenant_b, approver_role(db, tenant_b))
    await make_policy(tenant_b, step(judge_b), priority=9_999)
    await make_policy(tenant_a, step(judge), priority=9_999, company_id=str(other))
    off = await make_policy(tenant_a, step(judge), priority=9_999)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        await POLICIES.update(uow, off.id, ApprovalPolicyPatch(is_active=False), expected_version=off.row_version)
    async with unit_of_work(ctx_for(local.member), TxMode.WRITE) as uow:
        body = {
            "subject_type": SUBJECT,
            "name": "شعبه",
            "steps": [step(judge)],
            "company_id": str(here),
            "priority": 500,
        }
        assert (await POLICIES.create(uow, ApprovalPolicyIn.model_validate(body))).priority == 500


# ---------------------------------------------------------------- حساب سرویس خود تأییدکننده


@pytest.mark.inv("INV-SOD-01")
@pytest.mark.parametrize("creates_only", [False, True])
async def test_whoever_made_the_key_does_not_approve_what_the_key_sent(
    app: IdentityApp, db: Database, tenant_a: SeedTenant, creates_only: bool
) -> None:
    """سازندهٔ کلید حساب سرویس می‌تواند با آن سند بفرستد؛ پس خودش هم طرف درخواست است، پس از ابطال کلید هم."""
    with owned_documents():
        role = approver_role(db, tenant_a, KEYS, "core.role.assign", MEMBER_READ)
        maker, other = holder(db, tenant_a, role), holder(db, tenant_a, role)
        browser = await sign_in(app, tenant_a, maker)
        body = {"display_name": "فروشگاه اینترنتی", "role_ids": []}
        made = await browser.post("/core/service-accounts", body, headers=headers())
        assert made.status_code == 201, made.text
        robot = UUID(made.json()["id"])
        await make_policy(tenant_a, step(role))

        async def sent() -> UUID:
            """سندی که حساب سرویس فرستاده، یا سندی که او ساخته و همکاری فرستاده است."""
            if creates_only:
                return await submit(tenant_a.owner, subject(tenant_a, created_by=robot))
            return await submit(Member(tenant_a.ref, robot), subject(tenant_a))

        before = await sent()
        key = {
            "name": "کلید",
            "user_id": str(robot),
            "permissions": [MEMBER_READ],
            "expires_at": "2027-06-01T00:00:00Z",
        }
        created = await browser.post("/core/api-keys", key, headers=headers())
        assert created.status_code == 201, created.text
        after = await sent()
        gone = await browser.post(f"/core/api-keys/{created.json()['id']}/revoke", headers=headers())
        assert gone.is_success, gone.text
        revoked = await sent()

        async def waits_for(who: Person) -> set[UUID]:
            async with unit_of_work(ctx_for(who.member), TxMode.READ) as uow:
                stmt = await APPROVALS.requests(uow, inbox=True)
                return {row["id"] for row in (await uow.session.execute(stmt)).mappings()}

        assert await waits_for(other) == {before, after, revoked}
        assert await waits_for(maker) == {before}
        for request_id in (after, revoked):
            async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
                assert await APPROVALS.approvers(uow, request_id) == [other.user_id]
            with raises_problem(ErrorCode.SOD_VIOLATION):
                await decide(maker.member, request_id)
            assert (await decide(other.member, request_id)).status == "approved"
        assert (await decide(maker.member, before)).status == "approved"  # آن روز کلیدی نساخته بود
