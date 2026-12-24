"""راه‌های کناری به دسترسی دیگران: PIN همکار، زنده کردن عضو معلق و کلید حساب سرویس (ADR 0016 §۵).

هیچ‌کدام «دادن نقش» نیست، ولی هر کدام دسترسی یک نفر را به دست دیگری می‌رساند؛ پس همان قاعده را دارد: نه بیش از آنچه خود
کنشگر دارد.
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
    Documents,
    approver_role,
    holder,
    make_policy,
    owned_documents,
    read_request,
    step,
    subject,
    submit,
)
from tests.support.authz import assign, new_role
from tests.support.database import Database
from tests.support.identity import IdentityApp, NativeApp, Person, person, sign_in, signing_in, unlimited, value
from tests.support.identity_devices import pin_login, seat, set_pin, working_till
from tests.support.problems import raises_problem
from tests.support.runtime import rows
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant, ctx_for, just_now

from hesabketab.core.api import identity_devices
from hesabketab.core.api.authz import AuthzService
from hesabketab.core.api.identity_keys import ApiKeyCreate, ApiKeyService, ServiceAccountCreate
from hesabketab.core.api.identity_members import MemberService
from hesabketab.core.infra.identity_members import find_member
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.authorizer import ScopeRef
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router", "real_authorizer")]
MEMBERS, KEYS, READ = "core.member.manage", "core.api_key.manage", "core.member.read"
EXCEEDS = (403, "core.role.exceeds_own_access")


@pytest.fixture
async def app(
    app_settings: Settings, fake_sms: FakeSms, db_router: DbRouter, real_authorizer: None
) -> AsyncIterator[IdentityApp]:
    async with signing_in(unlimited(app_settings), fake_sms) as running:
        yield running


@pytest.fixture
def documents(app: IdentityApp) -> Iterator[Documents]:
    with owned_documents() as found:  # پس از ساختن برنامه، که درگاه‌ها را از نو می‌بندد
        yield found


def worker(db: Database, tenant: SeedTenant, *permissions: str, **limits: Any) -> Person:
    return holder(db, tenant, new_role(db, tenant, *permissions), **limits)


def answer(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json().get("code", "") if response.content else ""


def denied(db: Database, tenant: SeedTenant, action: str) -> list[dict[str, Any]]:
    found = rows(
        db,
        "SELECT * FROM core.audit_log WHERE tenant_id = %s AND outcome = 'denied' AND action = %s ORDER BY seq",
        tenant.id,
        action,
    )
    return [{**row, "details": json.loads(row["details"])} for row in found]


async def chosen(app: IdentityApp, till: Any, who: Person) -> NativeApp:
    return seat(app, till, await pin_login(till, who.membership_id))


# ---------------------------------------------------------------- PIN


@pytest.mark.inv("INV-IAM-06")
async def test_a_member_manager_does_not_become_a_stronger_colleague_through_his_pin(
    app: IdentityApp, db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    """مدیر اعضا PIN تأییدکننده را می‌گذاشت، با آن وارد صندوق می‌شد و سند خودش را به نام او تأیید می‌کرد."""
    approver = holder(db, tenant_a, approver_role(db, tenant_a))
    manager = worker(db, tenant_a, MEMBERS)
    await make_policy(tenant_a, step(approver))
    waiting = await submit(manager.member, subject(tenant_a))
    browser = await sign_in(app, tenant_a, manager)
    assert answer(await set_pin(browser, approver)) == EXCEEDS
    assert value(db, "SELECT count(*) FROM core.member_pin WHERE membership_id = %s", approver.membership_id) == 0
    [row] = denied(db, tenant_a, MEMBERS)
    assert (row["resource_id"], row["actor_user_id"]) == (approver.membership_id, manager.user_id)
    assert row["details"]["missing"] == ["core.approval.request.decide", "core.approval.request.read"]
    assert (await read_request(approver.member, waiting)).status == "pending"


@pytest.mark.inv("INV-IAM-06")
async def test_whose_pin_a_manager_sets(app: IdentityApp, db: Database, tenant_a: SeedTenant) -> None:
    """همهٔ انتساب‌های او را باید داشته باشد: مجوز، شرکت و مدت؛ نقش مالک را فقط مالک."""
    manager = worker(db, tenant_a, MEMBERS, READ, "core.approval.request.read")
    equal, junior = worker(db, tenant_a, READ, MEMBERS), worker(db, tenant_a, READ)
    idle, stronger = person(db, tenant_a), worker(db, tenant_a, "core.role.read")
    planned = worker(db, tenant_a, READ)
    assign(
        db,
        tenant_a,
        planned.membership_id,
        new_role(db, tenant_a, "core.role.read"),
        valid_from=just_now() + timedelta(days=1),
    )
    boss = person(db, tenant_a)
    assign(db, tenant_a, boss.membership_id, "owner")  # نقش «همهٔ مجوزها» بی مالکیت
    browser = await sign_in(app, tenant_a, manager)
    for who in (equal, junior, idle):
        assert (await set_pin(browser, who)).status_code == 204
    for who in (stronger, planned, boss):
        assert answer(await set_pin(browser, who)) == EXCEEDS

    # مدیری که خودش یک هفته دسترسی دارد دری نمی‌سازد که پس از رفتنش باز بماند
    guest = worker(db, tenant_a, MEMBERS, READ, valid_to=just_now() + timedelta(days=7))
    assert answer(await set_pin(await sign_in(app, tenant_a, guest), junior)) == EXCEEDS
    owner = person(db, tenant_a, owner=True)
    assert (await set_pin(await sign_in(app, tenant_a, owner), boss)).status_code == 204


@pytest.mark.inv("INV-IAM-06")
async def test_a_till_session_opened_with_a_pin_does_not_approve(
    app: IdentityApp, db: Database, tenant_a: SeedTenant, documents: Documents
) -> None:
    """PIN چهار تا شش رقم است. با آن می‌فروشند؛ پول را با عامل دوم تأیید می‌کنند."""
    approver = holder(db, tenant_a, approver_role(db, tenant_a, "pos.session.open", "core.device.manage"))
    await make_policy(tenant_a, step(approver))
    waiting = await submit(tenant_a.owner, subject(tenant_a))
    browser = await sign_in(app, tenant_a, approver)
    assert (await set_pin(browser, approver)).status_code == 204
    cashier = await chosen(app, await working_till(app, browser, tenant_a), approver)
    path = f"/core/approval-requests/{waiting}"
    assert (await cashier.get(path)).status_code == 200
    body = {"step_no": 1, "decision": "approve"}
    refused = await cashier.post(f"{path}/decisions", body, headers={"Idempotency-Key": str(uuid4())})
    assert answer(refused) == (401, "core.auth.mfa_step_up_required")
    assert documents.closed == []
    done = await browser.post(f"{path}/decisions", body, headers={"Idempotency-Key": str(uuid4())})
    assert (done.status_code, done.json()["status"]) == (200, "approved")


# ---------------------------------------------------------------- عضو معلق


@pytest.mark.inv("INV-AUTHZ-04")
async def test_reactivating_a_member_gives_his_roles_back_so_it_needs_them(db: Database, tenant_a: SeedTenant) -> None:
    """برگرداندن عضو معلق همهٔ نقش‌هایش را زنده می‌کند؛ پس همان قاعدهٔ دادن نقش را دارد."""
    manager = worker(db, tenant_a, MEMBERS, READ)
    junior, stronger, boss = worker(db, tenant_a, READ), worker(db, tenant_a, KEYS), person(db, tenant_a)
    assign(db, tenant_a, boss.membership_id, "owner")

    def version(who: Person) -> int:
        found = value(db, "SELECT row_version FROM core.tenant_membership WHERE id = %s", who.membership_id)
        assert isinstance(found, int)
        return found

    async def change(by: Person, who: Person, action: str) -> None:
        async with unit_of_work(ctx_for(by.member), TxMode.WRITE) as uow:
            await getattr(MemberService(), action)(uow, who.membership_id, expected_version=version(who))

    for who in (junior, stronger, boss):
        await change(manager, who, "suspend")  # بستن دسترسی همیشه ممکن است
    await change(manager, junior, "reactivate")
    for who in (stronger, boss):
        with raises_problem(ErrorCode.ROLE_EXCEEDS_OWN_ACCESS):
            await change(manager, who, "reactivate")
        assert value(db, "SELECT status FROM core.tenant_membership WHERE id = %s", who.membership_id) == "suspended"
    assert [row["resource_id"] for row in denied(db, tenant_a, MEMBERS)] == [stronger.membership_id, boss.membership_id]
    owner = person(db, tenant_a, owner=True)
    for who in (stronger, boss):
        await change(owner, who, "reactivate")


# ---------------------------------------------------------------- کلید API


async def service_account(tenant: SeedTenant, *roles: UUID) -> UUID:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        body = ServiceAccountCreate(display_name="فروشگاه اینترنتی", role_ids=list(roles))
        return (await ApiKeyService().create_service_account(uow, body)).id


def key_for(account: UUID | None, days: float, *permissions: str) -> ApiKeyCreate:
    return ApiKeyCreate.model_validate(
        {
            "name": "کلید",
            "user_id": account,
            "permissions": list(permissions or (READ,)),
            "expires_at": just_now() + timedelta(days=days),
        }
    )


@pytest.mark.inv("INV-IAM-10")
@pytest.mark.usefixtures("app")
async def test_a_key_is_not_made_with_access_that_was_taken_a_moment_ago(db: Database, tenant_a: SeedTenant) -> None:
    """مسیر مجوز را پیش از قفل سنجیده است. پس گرفتنی که در این میان COMMIT شده باید دیده شود."""
    role = new_role(db, tenant_a, KEYS, READ)
    author, account = person(db, tenant_a), await service_account(tenant_a, new_role(db, tenant_a, READ))
    held = assign(db, tenant_a, author.membership_id, role)
    with raises_problem(ErrorCode.AUTH_FORBIDDEN):
        async with unit_of_work(ctx_for(author.member), TxMode.WRITE) as uow:
            await AuthzService().require(uow, KEYS, ScopeRef())
            with db.admin() as conn:
                conn.execute(
                    "UPDATE core.role_assignment SET revoked_at = now(), revoked_by = %s WHERE id = %s",
                    (tenant_a.owner.user_id, held),
                )
            await ApiKeyService().create(uow, key_for(account, 30))
    assert rows(db, "SELECT 1 FROM core.api_key WHERE tenant_id = %s", tenant_a.id) == []


@pytest.mark.inv("INV-IAM-06")
async def test_a_pin_is_not_set_with_access_that_was_taken_a_moment_ago(
    app: IdentityApp, db: Database, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """همان مسابقه برای PIN: `core.member.manage` پس از قفل از نو خوانده می‌شود."""
    manager, cashier = worker(db, tenant_a, MEMBERS), person(db, tenant_a)
    browser = await sign_in(app, tenant_a, manager)
    find, seen = find_member, 0

    async def finding(*args: Any) -> Any:
        """در تراکنش نوشتن، میان بررسی نخست و قفل: دیگری نقش او را می‌گیرد."""
        nonlocal seen
        found = await find(*args)
        seen += args[0].writable
        if args[0].writable and seen == 1:
            await AuthzService().effective(args[0], fresh=True)  # همان که بررسی نخست در تراکنش می‌گذارد
            with db.admin() as conn:
                conn.execute(
                    "UPDATE core.role_assignment SET revoked_at = now(), revoked_by = %s WHERE membership_id = %s",
                    (tenant_a.owner.user_id, manager.membership_id),
                )
        return found

    monkeypatch.setattr(identity_devices, "find_member", finding)
    assert answer(await set_pin(browser, cashier)) == (403, "core.auth.forbidden")
    assert value(db, "SELECT count(*) FROM core.member_pin WHERE membership_id = %s", cashier.membership_id) == 0


@pytest.mark.inv("INV-IAM-10")
@pytest.mark.usefixtures("app")
async def test_a_guest_leaves_no_key_behind(db: Database, tenant_a: SeedTenant) -> None:
    """کلید حساب سرویس با رفتن سازنده‌اش نمی‌میرد، پس بیش از دسترسی خود او عمر نمی‌کند. کلید خود او با خودش می‌میرد."""
    guest = worker(db, tenant_a, KEYS, READ, valid_to=just_now() + timedelta(days=2))
    account = await service_account(tenant_a, new_role(db, tenant_a, READ))

    async def make(days: float, owner: UUID | None) -> None:
        async with unit_of_work(ctx_for(guest.member), TxMode.WRITE) as uow:
            await ApiKeyService().create(uow, key_for(owner, days))

    with raises_problem(ErrorCode.API_KEY_PERMISSION_NOT_ALLOWED):
        await make(399, account)
    await make(1, account)
    await make(399, None)
