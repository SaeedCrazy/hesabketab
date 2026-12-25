"""PIN صندوق در شرایط سخت: قفل هنگام hash، نشست پایان‌یافته، بازگشت از حذف، پایانهٔ فروش و کلید تکراری دستگاه
(INV-IAM-06، INV-IAM-08، INV-IAM-09، INV-IAM-16)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from typing import override
from uuid import UUID, uuid4

import psycopg
import pytest
from tests.support.database import Database
from tests.support.identity import (
    MANAGE,
    enter,
    execute,
    invite,
    join,
    person,
    sign_in,
    signing_in,
    unlimited,
    value,
)
from tests.support.identity_devices import (
    CASHIER,
    DeviceKey,
    enrolment,
    pin_login,
    register,
    seat,
    set_pin,
    token_for,
    working_till,
)
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant

from hesabketab.core.api.identity_terminal import device_terminals
from hesabketab.core.domain.identity_secrets import PasswordHashes
from hesabketab.core.infra.identity_runtime import Hasher
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

type Allow = Callable[..., object]


# ---------------------------------------------------------------- گذاشتن PIN


class Watching(Hasher):
    """هنگام hash یک کار از بیرون انجام می‌دهد؛ جای درخواست دیگری که در همان لحظه می‌رسد."""

    def __init__(self, during: Callable[[], None]) -> None:
        super().__init__(PasswordHashes(), threads=1)
        self.during = during
        self.hashed = 0

    @override
    async def hash(self, secret: str) -> str:
        self.hashed += 1
        self.during()
        return await super().hash(secret)


async def test_hashing_a_pin_holds_no_lock(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    """Argon2 ده‌ها میلی‌ثانیه است و در صف نخ‌ها بیشتر؛ در این مدت ردیف عضو نباید قفل باشد."""
    members_can(CASHIER)
    cashier = person(db, tenant_a)
    tried: list[bool] = []

    def lock() -> None:
        with db.admin() as conn:
            try:
                conn.execute(
                    "SELECT 1 FROM core.tenant_membership WHERE id = %s FOR UPDATE NOWAIT", (cashier.membership_id,)
                )
                tried.append(True)
            except psycopg.errors.LockNotAvailable:
                tried.append(False)

    async with signing_in(unlimited(app_settings), fake_sms, hasher=Watching(lock)) as app:
        browser = await sign_in(app, tenant_a, cashier, strong=False)
        assert (await set_pin(browser, cashier)).status_code == 204
    assert tried == [True]


async def test_a_member_removed_while_hashing_gets_no_pin(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    """آنچه پیش از hash سنجیده شده پس از قفل دوباره سنجیده می‌شود."""
    members_can({*CASHIER, "core.member.manage"})
    manager, cashier = person(db, tenant_a), person(db, tenant_a)

    def remove() -> None:
        execute(db, "UPDATE core.tenant_membership SET status = 'removed' WHERE id = %s", cashier.membership_id)

    async with signing_in(unlimited(app_settings), fake_sms, hasher=Watching(remove)) as app:
        browser = await sign_in(app, tenant_a, manager)
        refused = await set_pin(browser, cashier)
        assert (refused.status_code, refused.json()["code"]) == (409, "core.state.invalid_transition")
    assert value(db, "SELECT count(*) FROM core.member_pin WHERE membership_id = %s", cashier.membership_id) == 0


async def test_a_refused_pin_costs_no_hash(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can(CASHIER)
    manager, cashier = person(db, tenant_a), person(db, tenant_a)
    watching = Watching(lambda: None)
    async with signing_in(unlimited(app_settings), fake_sms, hasher=watching) as app:
        browser = await sign_in(app, tenant_a, manager)
        assert (await set_pin(browser, cashier)).status_code == 403
        assert (await set_pin(browser, manager, "1234")).status_code == 422
    assert watching.hashed == 0


@pytest.mark.inv("INV-IAM-16")
async def test_inv_iam_16_an_ended_session_cannot_set_the_owners_pin(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    """نشست در فرایند دیگری بسته شده و کش این فرایند هنوز آن را زنده می‌داند."""
    members_can(CASHIER)
    cashier = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, cashier, strong=False)
        assert (await browser.get("/core/members")).status_code == 200
        execute(
            db,
            "UPDATE core.user_session SET revoked_at = now(), revoke_reason = 'test' WHERE user_id = %s",
            cashier.user_id,
        )
        assert (await browser.get("/core/members")).status_code == 200  # کش
        assert (await set_pin(browser, cashier)).status_code == 401
    assert value(db, "SELECT count(*) FROM core.member_pin WHERE membership_id = %s", cashier.membership_id) == 0


async def test_a_session_waiting_for_its_second_factor_sets_no_pin(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can(CASHIER)
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who, strong=False)
        execute(db, "UPDATE core.app_user SET mfa_required = true WHERE id = %s", who.user_id)
        app.uncached()
        refused = await set_pin(browser, who)
        assert (refused.status_code, refused.json()["code"]) == (403, "core.auth.mfa_required")
    assert value(db, "SELECT count(*) FROM core.member_pin WHERE membership_id = %s", who.membership_id) == 0


@pytest.mark.inv("INV-IAM-08")
async def test_inv_iam_08_a_pin_and_a_till_session_do_not_survive_a_removal(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    """کسی که حذف شده و با دعوت تازه برگشته PIN تازه می‌خواهد و نشست صندوق پیشینش هم مرده می‌ماند."""
    members_can({*CASHIER, *MANAGE})
    boss, cashier = person(db, tenant_a, owner=True), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin, browser = await sign_in(app, tenant_a, boss), await sign_in(app, tenant_a, cashier, strong=False)
        await set_pin(browser, cashier)
        till = await working_till(app, admin, tenant_a)
        seated = seat(app, till, await pin_login(till, cashier.membership_id))
        path = f"/core/members/{cashier.membership_id}"
        assert (await admin.patch(path, {"status": "removed"}, version=1)).status_code == 200
        assert (await pin_login(till, cashier.membership_id)).status_code == 401
        assert (await invite(admin, cashier.phone)).status_code == 201
        back, joined = await join(app, tenant_a, cashier.phone)
        assert joined.json()["membership_id"] == str(cashier.membership_id)
        assert (await pin_login(till, cashier.membership_id)).status_code == 401
        app.uncached()
        members_can(CASHIER)  # نقش پیش از حذف برنمی‌گردد
        assert (await seated.get("/core/members")).status_code == 401
        listed = (await admin.get("/core/members")).json()["data"]
        assert next(m for m in listed if m["id"] == str(cashier.membership_id))["has_pin"] is False
        assert (await set_pin(back, cashier, "5937")).status_code == 204
        assert (await pin_login(till, cashier.membership_id, "5937")).status_code == 200


# ---------------------------------------------------------------- پایانهٔ فروش دستگاه


@dataclass
class Terminals:
    """جای ماژول صندوق: دستگاه ← پایانهٔ فعال آن."""

    of: dict[UUID, UUID] = field(default_factory=dict)

    async def terminal_of(self, uow: UnitOfWork, device_id: UUID) -> UUID | None:
        assert uow.ctx.tenant is not None
        return self.of.get(device_id)


@pytest.fixture
def unbound_terminals() -> Iterator[None]:
    """`create_app` درگاه‌ها را از نو می‌بندد؛ پس آزمون پس از ساختن برنامه پیاده‌سازی خودش را می‌گذارد."""
    yield
    device_terminals.clear()


@pytest.mark.inv("INV-IAM-06")
@pytest.mark.usefixtures("unbound_terminals")
async def test_inv_iam_06_a_cashier_opens_only_the_till_of_his_grant(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    """مجوز باز کردن صندوق به خود پایانه محدود می‌شود، نه فقط به شعبه؛ دو صندوق یک شعبه دو پایانه‌اند."""
    members_can(CASHIER)
    cashier = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, cashier, strong=False)
        await set_pin(browser, cashier)
        own, other, bare = [await working_till(app, browser, tenant_a) for _ in range(3)]
        mine, theirs = uuid4(), uuid4()
        device_terminals.clear()
        device_terminals.bind(Terminals({UUID(own.id): mine, UUID(other.id): theirs}))
        members_can(CASHIER, scopes={"pos_terminal_id": {mine}})
        assert (await pin_login(own, cashier.membership_id)).status_code == 200
        for till in (other, bare):  # صندوق دیگری، و دستگاهی که پایانه ندارد
            refused = await pin_login(till, cashier.membership_id)
            assert (refused.status_code, refused.json()["code"]) == (403, "core.auth.forbidden")
        members_can(CASHIER, scopes={"branch_id": {tenant_a.branch_id}})
        assert (await pin_login(other, cashier.membership_id)).status_code == 200


async def test_without_the_pos_module_a_terminal_grant_opens_nothing(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can(CASHIER)
    cashier = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, cashier, strong=False)
        await set_pin(browser, cashier)
        till = await working_till(app, browser, tenant_a)
        members_can(CASHIER, scopes={"pos_terminal_id": {uuid4()}})
        assert (await pin_login(till, cashier.membership_id)).status_code == 403
        members_can(CASHIER)
        assert (await pin_login(till, cashier.membership_id)).status_code == 200


# ---------------------------------------------------------------- ثبت دستگاه


@pytest.mark.inv("INV-IAM-09")
async def test_inv_iam_09_one_key_belongs_to_one_device(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    members_can: Allow,
) -> None:
    """کلیدی که پیش از این ثبت شده، در همین کسب‌وکار یا دیگری، دستگاه دوم نمی‌سازد و کد ثبت هم نمی‌سوزد."""
    members_can(CASHIER)
    who = person(db, tenant_a)
    enter(db, tenant_b, who.user_id)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        first = await working_till(app, await sign_in(app, tenant_a, who, strong=False), tenant_a)
        for tenant in (tenant_a, tenant_b):
            browser = await sign_in(app, tenant, who, strong=False)
            created = (await register(browser, tenant)).json()
            client = await app.native(tenant.ref, "pos")
            path, code = f"/core/devices/{created['id']}/enroll", created["enrollment_code"]
            taken = await client.post(path, enrolment(code, first.key))
            assert (taken.status_code, taken.json()["code"]) == (409, "core.device.key_in_use")
            assert (await client.post(path, enrolment(code, DeviceKey()))).status_code == 200


@pytest.mark.inv("INV-IAM-09")
async def test_inv_iam_09_a_device_that_lost_the_answer_goes_on_with_its_key(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    """پاسخ ثبت در راه گم شد: کد یک بار کار کرده است. دستگاه با همان کلید وارد می‌شود و کد تازه نمی‌خواهد."""
    members_can(CASHIER)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a), strong=False)
        created = (await register(browser, tenant_a)).json()
        key, client = DeviceKey(), await app.native(tenant_a.ref, "pos")
        path, body = f"/core/devices/{created['id']}/enroll", enrolment(created["enrollment_code"], key)

        await client.post(path, body)  # کسی پاسخ را نمی‌خواند
        repeated = await client.post(path, body)
        assert (repeated.status_code, repeated.json()["code"]) == (409, "core.device.enrollment_expired")
        assert (await token_for(client, created["id"], key)).status_code == 200
