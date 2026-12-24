"""دعوت در شرایط سخت: شماره‌ای که کس دیگری تأیید کرده، دعوت‌های هم‌زمان، دعوت‌کنندهٔ کنارگذاشته و نامی که کسب‌وکار دیگری نوشته
(INV-IAM-02، INV-IAM-08، INV-IAM-15، INV-TEN-09)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from structlog.testing import capture_logs
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.identity import (
    MANAGE,
    Browser,
    execute,
    invite,
    join,
    link_for,
    person,
    prove,
    role,
    sign_in,
    signing_in,
    status_of,
    unlimited,
    value,
)
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant, fake_mobile

from hesabketab.core.api import identity_members
from hesabketab.core.infra.identity_members import insert_invitation, strip_privileges
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

type Allow = Callable[..., object]


async def removed(browser: Browser, membership_id: UUID | str) -> httpx.Response:
    members = (await browser.get("/core/members?limit=200")).json()["data"]
    version = next(m["row_version"] for m in members if m["id"] == str(membership_id))
    return await browser.patch(f"/core/members/{membership_id}", {"status": "removed"}, version=version)


def owned_by_invitee(db: Database, tenant: SeedTenant, phone: str) -> list[tuple[str, str]]:
    """(کاربر، وضعیت) همهٔ عضویت‌های این کسب‌وکار که به این شماره می‌رسند."""
    with db.admin() as conn:
        rows = conn.execute(
            "SELECT m.user_id::text, m.status FROM core.tenant_membership m"
            " JOIN core.user_login_identifier i ON i.user_id = m.user_id"
            " WHERE m.tenant_id = %s AND i.value = %s ORDER BY m.status",
            (tenant.id, phone),
        ).fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]


# ---------------------------------------------------------------- شماره‌ای که پس از دعوت صاحب حساب شد


@pytest.mark.inv("INV-IAM-02")
async def test_inv_iam_02_the_account_that_verified_the_number_accepts_the_earlier_invitation(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    """دعوت اول یک کاربر موقت ساخته بود. همان شماره بعد در کسب‌وکار دیگری حساب واقعی گرفت؛ دعوت نباید بن‌بست شود."""
    allow_permissions({*MANAGE, "core.role.assign"})
    boss, phone = person(db, tenant_a, owner=True), fake_mobile()
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        accountant = role(db, tenant_a, "accountant")
        first = (await invite(admin, phone, role_ids=[str(accountant)])).json()["membership_id"]
        invitation, token = await link_for(app, phone)
        known = person(db, tenant_b, "صاحب شماره", phone=phone)

        guest = await app.browser(tenant_a.ref)
        entered = await prove(app, guest, phone, token)
        assert entered.status_code == 200, entered.text
        assert entered.json()["session"]["user_id"] == str(known.user_id)
        joined = await guest.post(f"/core/members/invitations/{invitation}/accept", {"token": token})
        assert joined.status_code == 200, joined.text
        assert (await guest.get("/me")).json()["display_name"] == "کاربر صاحب شماره"  # نام خودش، نه نام دعوت

        membership = joined.json()["membership_id"]
        assert status_of(db, membership) == "active"
        assert status_of(db, first) == "removed"  # عضویت موقت کنار رفت و دو بار شمرده نمی‌شود
        assert (str(known.user_id), "active") in owned_by_invitee(db, tenant_a, phone)
        granted = "SELECT role_id FROM core.role_assignment WHERE membership_id = %s AND revoked_at IS NULL"
        assert value(db, granted, membership) == accountant
        again = await guest.post(f"/core/members/invitations/{invitation}/accept", {"token": token})
        assert again.json()["code"] == "core.member.invitation_invalid"


@pytest.mark.inv("INV-IAM-15")
async def test_inv_iam_15_moving_an_invitation_still_needs_the_invited_number(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    """حسابی که شمارهٔ دیگری دارد، عضو باشد یا نه، دعوت را به نام خود نمی‌زند؛ عضو معلق هم با شمارهٔ خودش برنمی‌گردد."""
    allow_permissions(MANAGE)
    boss, phone = person(db, tenant_a, owner=True), fake_mobile()
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        await invite(admin, phone)
        invitation, token = await link_for(app, phone)
        path = f"/core/members/invitations/{invitation}/accept"
        stranger = await sign_in(app, tenant_a, person(db, tenant_a))
        assert (await stranger.post(path, {"token": token})).json()["code"] == "core.member.not_invitee"

        # صاحب شماره در همین کسب‌وکار عضو است: دعوت چیزی به او نمی‌افزاید
        known = person(db, tenant_a, phone=phone)
        member = await sign_in(app, tenant_a, known)
        already = await member.post(path, {"token": token})
        assert (already.status_code, already.json()["code"]) == (409, "core.member.already_member")
        suspended = await admin.patch(f"/core/members/{known.membership_id}", {"status": "suspended"}, version=1)
        assert suspended.status_code == 200, suspended.text
        app.uncached()
        back = await member.post(path, {"token": token})
        assert back.status_code == 409, back.text
        assert status_of(db, known.membership_id) == "suspended"


async def test_a_new_invitation_replaces_the_temporary_member_of_the_same_number(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    allow_permissions(MANAGE)
    boss, phone, other = person(db, tenant_a, owner=True), fake_mobile(), fake_mobile()
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        stale = (await invite(admin, phone)).json()["membership_id"]
        untouched = (await invite(admin, other)).json()["membership_id"]
        _, dead = await link_for(app, phone)
        known = person(db, tenant_b, phone=phone)
        fresh = (await invite(admin, phone)).json()["membership_id"]
        assert fresh != stale
        assert [status_of(db, m) for m in (stale, fresh, untouched)] == ["removed", "invited", "invited"]
        assert owned_by_invitee(db, tenant_a, phone)[0] == (str(known.user_id), "invited")
        waiting = (await admin.get("/core/members?status=invited")).json()["data"]
        assert sorted(m["phone"] for m in waiting) == sorted([phone, other])
        guest = await app.browser(tenant_a.ref)
        asked = await guest.post("/auth/otp/request", {"purpose": "invitation", "token": dead})
        assert asked.json()["code"] == "core.member.invitation_invalid"
        assert (await join(app, tenant_a, phone))[1].status_code == 200


# ---------------------------------------------------------------- هم‌زمانی


async def test_parallel_invitations_of_a_new_number_make_one_member(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions(MANAGE)
    boss = person(db, tenant_a, owner=True)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admins = [await sign_in(app, tenant_a, boss) for _ in range(4)]
        for _ in range(3):
            phone = fake_mobile()
            answers = await race(4, lambda n, phone=phone: invite(admins[n], phone))  # type: ignore[misc]
            assert [getattr(a, "status_code", 0) for a in answers] == [201] * 4, answers
            assert [status for _, status in owned_by_invitee(db, tenant_a, phone)] == ["invited"]
            living = (
                "SELECT count(*) FROM core.membership_invitation"
                " WHERE tenant_id = %s AND destination = %s AND revoked_at IS NULL"
            )
            assert value(db, living, tenant_a.id, phone) == 1


def _deadlock_once(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """نخستین تلاش هر درخواست دعوت با خطای واقعی بن‌بست پایگاه داده برمی‌گردد."""
    attempts = [0]

    async def insert(uow: UnitOfWork, *args: Any, **kwargs: Any) -> UUID:
        attempts[0] += 1
        if attempts[0] == 1:
            await uow.session.execute(text("DO $$ BEGIN RAISE EXCEPTION 'probe' USING ERRCODE = '40P01'; END $$"))
        return await insert_invitation(uow, *args, **kwargs)

    monkeypatch.setattr(identity_members, "insert_invitation", insert)
    return attempts


async def test_a_retried_invitation_counts_once(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """سقف «یک پیامک در دقیقه» برای درخواست است، نه برای تلاش‌های درونی سرور پس از بن‌بست."""
    allow_permissions(MANAGE)
    boss, phone = person(db, tenant_a, owner=True), fake_mobile()
    async with signing_in(app_settings, fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        attempts = _deadlock_once(monkeypatch)
        first = await invite(admin, phone)
        assert first.status_code == 201, first.text
        assert attempts == [2]
        second = await invite(admin, phone)
        assert second.status_code == 429  # درخواست دوم همان دقیقه درخواست تازه است


async def test_accepting_and_removing_at_once_never_deadlock(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """هر دو اول عضویت و سپس دعوت را قفل می‌کنند. حذف‌کننده میان دو قفل نگه داشته می‌شود تا پذیرنده برسد."""
    allow_permissions(MANAGE)
    boss, phone = person(db, tenant_a, owner=True), fake_mobile()
    holding = asyncio.Event()

    async def slow(*args: Any, **kwargs: Any) -> Any:
        holding.set()
        await asyncio.sleep(0.4)
        return await strip_privileges(*args, **kwargs)

    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        membership = (await invite(admin, phone)).json()["membership_id"]
        invitation, token = await link_for(app, phone)
        guest = await app.browser(tenant_a.ref)
        assert (await prove(app, guest, phone, token)).status_code == 200
        monkeypatch.setattr(identity_members, "strip_privileges", slow)

        async def accept() -> httpx.Response:
            await holding.wait()
            body = {"token": token, "display_name": "مهمان"}
            return await guest.post(f"/core/members/invitations/{invitation}/accept", body)

        with capture_logs() as logs:
            gone, refused = await asyncio.gather(removed(admin, membership), accept())
        assert gone.status_code == 200, gone.text
        assert (refused.status_code, refused.json()["code"]) == (409, "core.member.invitation_invalid")
        assert [line for line in logs if line["event"] == "transaction_retried"] == []
    assert status_of(db, membership) == "removed"


async def test_two_managers_suspending_each_other_leave_one(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions(MANAGE)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        for _ in range(4):
            pair = [person(db, tenant_a), person(db, tenant_a)]
            browsers = [await sign_in(app, tenant_a, who) for who in pair]

            def suspend(n: int, pair: Any = pair, browsers: Any = browsers) -> Awaitable[httpx.Response]:
                other = pair[1 - n].membership_id
                answer: Awaitable[httpx.Response] = browsers[n].patch(
                    f"/core/members/{other}", {"status": "suspended"}, version=1
                )
                return answer

            with capture_logs() as logs:
                answers = await race(2, suspend)
            codes = sorted(getattr(a, "status_code", 0) for a in answers)
            assert codes in ([200, 401], [200, 404]), [getattr(a, "text", a) for a in answers]
            assert sorted(status_of(db, who.membership_id) for who in pair) == ["active", "suspended"]
            assert [line for line in logs if line["event"] == "transaction_retried"] == []


# ---------------------------------------------------------------- دعوت‌کنندهٔ کنارگذاشته


@pytest.mark.inv("INV-IAM-08")
@pytest.mark.parametrize("change", ["suspended", "removed"])
async def test_inv_iam_08_an_invitation_in_flight_does_not_outlive_its_author(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """دعوت در راه است که مدیر دیگری نویسندهٔ آن را کنار می‌گذارد: یا دعوت هم لغو می‌شود یا اصلاً ثبت نمی‌شود."""
    allow_permissions(MANAGE)
    boss, helper = person(db, tenant_a, owner=True), person(db, tenant_a)
    phone, writing = fake_mobile(), asyncio.Event()

    async def slow(*args: Any, **kwargs: Any) -> UUID:
        writing.set()
        await asyncio.sleep(0.4)
        return await insert_invitation(*args, **kwargs)

    monkeypatch.setattr(identity_members, "insert_invitation", slow)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin, assistant = await sign_in(app, tenant_a, boss), await sign_in(app, tenant_a, helper)

        async def stop() -> httpx.Response:
            await writing.wait()
            return await admin.patch(f"/core/members/{helper.membership_id}", {"status": change}, version=1)

        _, stopped = await asyncio.gather(invite(assistant, phone), stop())
        assert stopped.status_code == 200, stopped.text
    living = (
        "SELECT count(*) FROM core.membership_invitation"
        " WHERE created_by = %s AND revoked_at IS NULL AND accepted_at IS NULL"
    )
    assert value(db, living, helper.user_id) == 0


@pytest.mark.inv("INV-IAM-08")
async def test_inv_iam_08_an_invitation_needs_an_author_who_is_still_a_member(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    """لایهٔ دوم: حتی دعوتی که لغو نشده مانده باشد با نویسندهٔ کنارگذاشته کار نمی‌کند."""
    allow_permissions(MANAGE)
    helper, phone = person(db, tenant_a), fake_mobile()
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        await invite(await sign_in(app, tenant_a, helper), phone)
        invitation, token = await link_for(app, phone)
        guest = await app.browser(tenant_a.ref)
        assert (await prove(app, guest, phone, token)).status_code == 200
        execute(db, "UPDATE core.tenant_membership SET status = 'suspended' WHERE id = %s", helper.membership_id)
        path, body = f"/core/members/invitations/{invitation}/accept", {"token": token, "display_name": "مهمان"}
        assert (await guest.post(path, body)).json()["code"] == "core.member.invitation_invalid"
        asked = await guest.post("/auth/otp/request", {"purpose": "invitation", "token": token})
        assert asked.json()["code"] == "core.member.invitation_invalid"


async def test_a_removed_member_does_not_return_with_an_older_invitation_of_his_number(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    """دعوتی باز به شماره‌ای مانده است که بعدها عضو دیگری آن را تأیید کرد. حذف آن عضو این راه را هم می‌بندد."""
    allow_permissions(MANAGE)
    boss, phone = person(db, tenant_a, owner=True), fake_mobile()
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        await invite(admin, phone)
        _, token = await link_for(app, phone)
        known = person(db, tenant_a, phone=phone)
        assert (await removed(admin, known.membership_id)).status_code == 200
        guest = await app.browser(tenant_a.ref)
        asked = await guest.post("/auth/otp/request", {"purpose": "invitation", "token": token})
        assert asked.json()["code"] == "core.member.invitation_invalid"


async def test_an_invitation_with_roles_is_critical(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    """دعوت با نقش یعنی دادن دسترسی؛ مثل انتساب نقش عامل دوم تازه می‌خواهد. دعوت بی نقش نه."""
    allow_permissions({*MANAGE, "core.role.assign"})
    helper = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, helper)
        execute(
            db, "UPDATE core.user_session SET mfa_at = now() - interval '16 minutes' WHERE user_id = %s", helper.user_id
        )
        app.uncached()
        roles, phone = [str(role(db, tenant_a, "accountant"))], fake_mobile()
        refused = await invite(browser, phone, role_ids=roles)
        assert (refused.status_code, refused.json()["code"]) == (401, "core.auth.mfa_step_up_required")
        assert (await invite(browser, phone)).status_code == 201
        await app.step_up(browser, helper)
        assert (await invite(browser, phone, role_ids=roles)).status_code == 201


# ---------------------------------------------------------------- آنچه دعوت لو نمی‌دهد


@pytest.mark.inv("INV-TEN-09")
async def test_inv_ten_09_an_invitation_does_not_tell_whether_the_account_exists(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    """شناسهٔ کاربر uuidv7 است و زمان ساخت حساب را در خود دارد؛ پیش از پذیرش نه در پاسخ است و نه در رویداد."""
    allow_permissions(MANAGE)
    boss, known = person(db, tenant_a, owner=True), person(db, tenant_b)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        membership = (await invite(admin, known.phone)).json()["membership_id"]
        listed = (await admin.get("/core/members")).json()["data"]
        users = {m["id"]: m["user_id"] for m in listed}
        assert users[membership] is None
        assert users[str(boss.membership_id)] == str(boss.user_id)
        gone = await removed(admin, membership)
        assert gone.json()["user_id"] is None
        with db.admin() as conn:
            rows = conn.execute(
                "SELECT event_type, payload::text FROM core.outbox_event WHERE aggregate_id = %s ORDER BY id",
                (UUID(membership),),
            ).fetchall()
            audited = conn.execute(
                "SELECT details::text FROM core.audit_log WHERE resource_id = %s", (UUID(membership),)
            ).fetchall()
        assert {row[0] for row in rows} >= {"core.member.invited", "core.member.removed"}
        assert str(known.user_id) not in repr([*rows, *audited])


async def test_invitations_of_one_workspace_have_an_hourly_ceiling(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """هر دعوت یک پیامک به شمارهٔ دلخواه است؛ سقف آن از سقف نوشتن‌های عادی خیلی کمتر است و برای هر کسب‌وکار جداست."""
    allow_permissions(MANAGE)
    assert identity_members.INVITATIONS_PER_WORKSPACE.quota <= 30
    assert identity_members.INVITATIONS_PER_WORKSPACE.window_s == 3600
    monkeypatch.setattr(
        identity_members, "INVITATIONS_PER_WORKSPACE", type(identity_members.INVITATIONS_PER_WORKSPACE)(3, 3600)
    )
    bosses = [person(db, tenant_a, owner=True), person(db, tenant_a, owner=True), person(db, tenant_b, owner=True)]
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        first, second = [await sign_in(app, tenant_a, who) for who in bosses[:2]]
        other = await sign_in(app, tenant_b, bosses[2])
        sent = [(await invite(browser, fake_mobile())).status_code for browser in (first, second, first)]
        assert sent == [201] * 3
        full = await invite(second, fake_mobile())
        assert (full.status_code, full.json()["code"]) == (429, "core.rate_limit.exceeded")
        assert int(full.headers["Retry-After"]) > 0
        assert (await invite(other, fake_mobile())).status_code == 201


async def test_the_name_one_workspace_typed_is_not_shown_to_another(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    """کاربر موقت میان کسب‌وکارها مشترک است؛ هر که زودتر دعوت کرده نامش را نوشته. نام را خود شخص هنگام پذیرش می‌گوید."""
    allow_permissions(MANAGE)
    first, second, phone = person(db, tenant_a, owner=True), person(db, tenant_b, owner=True), fake_mobile()
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        await invite(await sign_in(app, tenant_a, first), phone, display_name="بدهکار بدحساب")
        _, earlier = await link_for(app, phone)
        admin = await sign_in(app, tenant_b, second)
        created = await invite(admin, phone, display_name="خانم کریمی")
        invitation, token = await link_for(app, phone)
        guest = await app.browser(tenant_b.ref)
        assert (await prove(app, guest, phone, token)).status_code == 200
        path = f"/core/members/invitations/{invitation}/accept"
        nameless = await guest.post(path, {"token": token})
        assert nameless.status_code == 422, nameless.text
        assert [(e["pointer"], e["code"]) for e in nameless.json()["errors"]] == [
            ("/display_name", "core.validation.missing")
        ]
        assert status_of(db, created.json()["membership_id"]) == "invited"  # چیزی نیمه‌کاره نماند
        joined = await guest.post(path, {"token": token, "display_name": "  مینا   كريمي "})
        assert joined.status_code == 200, joined.text
        seen = (await admin.get("/core/members")).text
        assert "بدهکار" not in seen
        assert "مینا کریمی" in seen
        # حسابی که نام خودش را دارد دیگر پرسیده نمی‌شود و دعوت‌کنندهٔ بعدی هم آن را عوض نمی‌کند
        here = await app.browser(tenant_a.ref)
        assert (await prove(app, here, phone, earlier)).status_code == 200
        first_id = value(
            db,
            "SELECT id FROM core.membership_invitation WHERE tenant_id = %s AND destination = %s",
            tenant_a.id,
            phone,
        )
        accepted = await here.post(
            f"/core/members/invitations/{first_id}/accept", {"token": earlier, "display_name": "نام دیگر"}
        )
        assert accepted.status_code == 200, accepted.text
        assert (await here.get("/me")).json()["display_name"] == "مینا کریمی"


# ---------------------------------------------------------------- بازگشت از حذف


@pytest.mark.inv("INV-IAM-08")
async def test_inv_iam_08_a_session_from_before_the_removal_stays_dead_after_returning(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    allow_permissions(MANAGE)
    boss, target = person(db, tenant_a, owner=True), person(db, tenant_a)
    execute(
        db,
        "INSERT INTO core.tenant_membership (id, tenant_id, user_id, status, joined_at)"
        " VALUES (%s, %s, %s, 'active', now())",
        uuid4(),
        tenant_b.id,
        target.user_id,
    )
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        lost, elsewhere = await sign_in(app, tenant_a, target), await sign_in(app, tenant_b, target)
        assert (await lost.get("/core/members")).status_code == 200
        assert (await removed(admin, target.membership_id)).status_code == 200
        assert (await lost.get("/core/members")).status_code == 404
        assert (await invite(admin, target.phone)).status_code == 201
        back, joined = await join(app, tenant_a, target.phone)
        assert joined.status_code == 200, joined.text
        assert (await back.get("/core/members")).status_code == 200
        app.uncached()
        assert (await lost.get("/core/members")).status_code == 401  # نشست گوشی گم‌شده با بازگشت زنده نمی‌شود
        assert (await elsewhere.get("/core/members")).status_code == 200
