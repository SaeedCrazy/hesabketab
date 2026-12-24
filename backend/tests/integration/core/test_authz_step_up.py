"""عامل دوم تازه برای کار بحرانی (INV-AUTHZ-07) و ممیزی رد شدن مجوز حساس (۰۲ §۵.۳، §۵.۵)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from tests.support.authz import assign, new_role, take_back
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.identity import Person, person
from tests.support.problems import raises_problem
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, ctx_for, just_now, open_support_session

from hesabketab.core.api import ApiKeyService, WebhookEndpointIn, WebhookService
from hesabketab.core.api.authz import AuthzService
from hesabketab.kernel.context import Principal, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.authorizer import ScopeRef
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router", "real_authorizer")]
AUTHZ = AuthzService()
STALE = timedelta(minutes=15, seconds=1)
FRESH = timedelta(minutes=14, seconds=50)


def denied(db: Database, tenant: SeedTenant) -> list[dict[str, Any]]:
    return rows(db, "SELECT * FROM core.audit_log WHERE tenant_id = %s AND outcome = 'denied' ORDER BY seq", tenant.id)


async def outcome(tenant: SeedTenant, permission: str, mode: TxMode, **ctx: Any) -> ErrorCode | None:
    try:
        async with unit_of_work(ctx_for(tenant.owner, **ctx), mode) as uow:
            await AUTHZ.require(uow, permission, ScopeRef())
    except ProblemError as exc:
        return exc.code
    return None


@pytest.mark.inv("INV-AUTHZ-07")
async def test_inv_authz_07_every_critical_permission_needs_a_second_factor_younger_than_15_minutes(
    db: Database, tenant_a: SeedTenant
) -> None:
    """همهٔ کاتالوگ، نه نمونه: مجوز بحرانی ماژول‌های آینده هم همین‌جا سنجیده می‌شود."""
    catalog = {r["code"]: r["risk"] for r in rows(db, "SELECT code, risk FROM core.permission")}
    assert "critical" in catalog.values()
    now = just_now()
    for code, risk in catalog.items():
        for mfa_at in (None, now - STALE):
            got = await outcome(tenant_a, code, TxMode.WRITE, mfa_at=mfa_at)
            assert got is (ErrorCode.AUTH_MFA_STEP_UP_REQUIRED if risk == "critical" else None), (code, mfa_at)
        assert await outcome(tenant_a, code, TxMode.WRITE, mfa_at=just_now() - FRESH) is None, code
    assert denied(db, tenant_a) == []  # مجوزش را دارد؛ خواستن عامل دوم رد دسترسی نیست


@pytest.mark.inv("INV-AUTHZ-07")
@pytest.mark.parametrize(
    ("permission", "needed"),
    [
        ("core.role.manage", False),  # فهرست قاعده‌ها و نقش‌ها
        ("core.approval.policy.manage", False),
        ("payroll.salary.read", True),  # خود دیدن، کار بحرانی است
        ("payroll.payslip.read", True),
        ("core.export.download", True),
        ("ledger.eledger.export", True),
    ],
)
async def test_reading_needs_it_only_when_the_reading_itself_is_critical(
    tenant_a: SeedTenant, permission: str, needed: bool
) -> None:
    got = await outcome(tenant_a, permission, TxMode.READ, mfa_at=None)
    assert got is (ErrorCode.AUTH_MFA_STEP_UP_REQUIRED if needed else None)
    async with unit_of_work(ctx_for(tenant_a.owner, mfa_at=None), TxMode.READ) as uow:
        assert await AUTHZ.holds(uow, permission)  # پرسش بی خطا: دکمه دیده می‌شود و فشردنش عامل دوم می‌خواهد
        if needed:
            with raises_problem(ErrorCode.AUTH_MFA_STEP_UP_REQUIRED):
                await AUTHZ.scope_filter(uow, permission)


@pytest.mark.inv("INV-AUTHZ-07")
async def test_an_api_key_has_no_second_factor_and_gets_only_what_is_open_to_machines(
    db: Database, tenant_a: SeedTenant
) -> None:
    catalog = rows(
        db, "SELECT code, risk, allow_service_account FROM core.permission WHERE module IN ('core', 'ledger')"
    )
    machine = Principal("user", tenant_a.owner.user_id, api_key_id=uuid4())
    for row in catalog:
        got = await outcome(tenant_a, row["code"], TxMode.WRITE, mfa_at=None, principal=machine)
        assert got is (None if row["allow_service_account"] else ErrorCode.AUTH_FORBIDDEN), row


# ---------------------------------------------------------------- ممیزی رد


@pytest.fixture
async def edge(app_settings: Settings, db_router: DbRouter) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings) as running:
        yield running


async def test_a_denied_sensitive_permission_leaves_one_row_even_from_a_read(
    edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant
) -> None:
    """درز S04: رد `core.device.manage` درست یک ردیف `denied` دارد، هرچند تراکنشش فقط‌خواندنی است و برگشته."""
    who = person(db, tenant_a)
    assign(db, tenant_a, who.membership_id, new_role(db, tenant_a, "core.member.read"))
    api = await edge.client(who.member)
    refused = await api.get("/api/v1/core/devices")
    assert (refused.status_code, refused.json()["code"]) == (403, "core.auth.forbidden")
    [row] = denied(db, tenant_a)
    assert (row["action"], row["actor_user_id"], row["request_id"]) == (
        "core.device.manage",
        who.user_id,
        refused.json()["instance"].removeprefix("urn:hk:request:"),
    )
    # بحرانی و نوشتنی هم؛ عادی نه، وگرنه هر منوی پنهان ممیزی را پر می‌کرد
    body = {"name": "نقش", "permissions": []}
    assert (await api.post("/api/v1/core/roles", json=body)).status_code == 403
    assert (await api.get("/api/v1/core/jobs")).status_code == 403
    assert [r["action"] for r in denied(db, tenant_a)] == ["core.device.manage", "core.role.manage"]
    assert (await api.get("/api/v1/core/members")).status_code == 200


async def test_an_unknown_permission_is_refused_and_recorded_even_for_the_owner(
    db: Database, tenant_a: SeedTenant
) -> None:
    for mode in (TxMode.READ, TxMode.WRITE):
        assert await outcome(tenant_a, "core.no.such", mode) is ErrorCode.AUTH_FORBIDDEN
        async with unit_of_work(ctx_for(tenant_a.owner), mode) as uow:
            assert not await AUTHZ.holds(uow, "core.no.such")
            with raises_problem(ErrorCode.AUTH_FORBIDDEN):
                await AUTHZ.scope_filter(uow, "core.no.such")
    assert {r["action"] for r in denied(db, tenant_a)} == {"core.no.such"}


async def test_who_never_holds_a_permission(db: Database, tenant_a: SeedTenant) -> None:
    """گواهی دستگاه، ناشناس و سامانه مجوز کاربر ندارند؛ هرچند همان تراکنش کاربرِ دارای مجوز را هم بشناسد."""
    for principal in (
        Principal("device", None, device_id=uuid4()),
        Principal("device", tenant_a.owner.user_id, device_id=uuid4()),  # صندوق‌دارِ پشت دستگاه هم گواهی دستگاه است
        Principal("anonymous", None),
        Principal("system", None),
    ):
        for code in ("core.member.read", "core.device.manage"):
            async with unit_of_work(ctx_for(tenant_a.owner, principal=principal), TxMode.READ) as uow:
                assert not await AUTHZ.holds(uow, code), principal


async def test_impersonation_denies_export_permissions(db: Database, tenant_a: SeedTenant) -> None:
    """تصمیم مالک D4-2: پشتیبان، حتی به‌جای مالک و با رضایت نوشتن، هیچ خروجی‌ای نمی‌گیرد."""
    exports = [
        r["code"]
        for r in rows(
            db,
            "SELECT code FROM core.permission WHERE code LIKE '%%.export' OR code LIKE '%%.download'"
            " OR code LIKE 'core.export.%%'",
        )
    ]
    assert len(exports) >= 5
    for mode in ("read_only", "read_write"):
        support = open_support_session(db, tenant_a, mode, target=tenant_a.owner.user_id)
        async with unit_of_work(ctx_for(tenant_a.owner, impersonation=support), TxMode.READ) as uow:
            assert [code for code in exports if await AUTHZ.holds(uow, code)] == []
            assert await AUTHZ.holds(uow, "ledger.report.read")
            assert await AUTHZ.holds(uow, "core.role.manage") is False


# ---------------------------------------------------------------- فیلد محافظت‌شده


@pytest.mark.inv("INV-AUTHZ-07")
async def test_inv_authz_07_writing_a_guarded_field_needs_all_that_its_permission_needs(
    db: Database, tenant_a: SeedTenant
) -> None:
    """شمارهٔ عضو با `core.member.manage` (بحرانی) نوشته می‌شود: نوشتن فیلد نه عامل دوم را دور می‌زند و نه ممیزی رد را."""
    clerk = person(db, tenant_a)
    assign(db, tenant_a, clerk.membership_id, new_role(db, tenant_a, "core.member.read", "core.member.contact.read"))

    async def write(*fields: str, member: Any = tenant_a.owner, **ctx: Any) -> None:
        async with unit_of_work(ctx_for(member, **ctx), TxMode.WRITE) as uow:
            await AUTHZ.require_fields(uow, "core.member", fields)

    await write("phone")
    await write("phone", mfa_at=just_now() - FRESH)
    for mfa_at in (None, just_now() - STALE):
        with raises_problem(ErrorCode.AUTH_MFA_STEP_UP_REQUIRED):
            await write("phone", mfa_at=mfa_at)
        await write("display_name", mfa_at=mfa_at)  # محافظ ندارد
    assert denied(db, tenant_a) == []
    with raises_problem(ErrorCode.FIELD_WRITE_DENIED) as caught:
        await write("display_name", "phone", member=clerk.member)
    assert caught.value.params == {"field": "phone"}
    assert [row["action"] for row in denied(db, tenant_a)] == ["core.member.manage"]


async def test_a_critical_permission_of_a_field_is_read_from_the_database(db: Database, tenant_a: SeedTenant) -> None:
    """مثل هر کار بحرانی: مجوزی که با دست از نقش برداشته شده و نسخهٔ نقش را بالا نبرده، دیگر فیلد را باز نمی‌کند."""
    role, who = new_role(db, tenant_a, "core.member.manage"), person(db, tenant_a)
    assign(db, tenant_a, who.membership_id, role)

    async def write() -> None:
        async with unit_of_work(ctx_for(who.member), TxMode.WRITE) as uow:
            await AUTHZ.holds(uow, "core.member.read")  # کش نقش گرم می‌شود
            await AUTHZ.require_fields(uow, "core.member", ["phone"])

    await write()
    with db.admin() as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute("DELETE FROM core.role_permission WHERE role_id = %s", (role,))
    with raises_problem(ErrorCode.FIELD_WRITE_DENIED):
        await write()


def _new_webhook(uow: UnitOfWork) -> Awaitable[object]:
    return WebhookService().create_endpoint(uow, WebhookEndpointIn(url="https://example.com/", event_types=["*"]))


def _end_key(uow: UnitOfWork) -> Awaitable[object]:
    return ApiKeyService().revoke(uow, uuid4())


@pytest.mark.parametrize(
    ("permission", "work"), [("core.webhook.manage", _new_webhook), ("core.api_key.manage", _end_key)]
)
async def test_a_role_taken_while_a_critical_request_waits_does_not_count(
    db: Database, tenant_a: SeedTenant, permission: str, work: Callable[[UnitOfWork], Awaitable[object]]
) -> None:
    """مسیر HTTP مجوز را پیش از قفل‌ها می‌خواند. نقشی که پس از آن و پیش از خود کار گرفته شود دیگر چیزی نمی‌دهد."""
    helper: Person = person(db, tenant_a)
    assignment = assign(db, tenant_a, helper.membership_id, new_role(db, tenant_a, permission))
    async with unit_of_work(ctx_for(helper.member), TxMode.WRITE) as uow:
        await AUTHZ.require(uow, permission, ScopeRef())  # کاری که hk_route می‌کند
        take_back(db, assignment)
        with raises_problem(ErrorCode.AUTH_FORBIDDEN):
            await work(uow)
