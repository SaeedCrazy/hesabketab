"""عضویت از راه HTTP: دعوت، پذیرش، تعلیق، حذف و مالکیت (INV-TEN-09، INV-IAM-07، INV-IAM-15)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import timedelta
from functools import partial
from uuid import UUID, uuid4

import httpx
import pytest
from tests.support.authz import assign, new_role
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.identity import (
    MANAGE,
    PASSWORD,
    Browser,
    Person,
    enter,
    execute,
    invite,
    link_for,
    owner_membership,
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

from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

type Allow = Callable[..., object]


# ---------------------------------------------------------------- دعوت و پذیرش


@pytest.mark.inv("INV-IAM-15")
async def test_inv_iam_15_an_invited_person_joins_only_by_proving_the_number(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can({*MANAGE, "core.role.assign"})
    boss, phone = person(db, tenant_a, owner=True), fake_mobile()
    async with signing_in(unlimited(app_settings), fake_sms, app_domain="hesab.example") as app:
        admin = await sign_in(app, tenant_a, boss)
        roles = [str(role(db, tenant_a, "accountant"))]
        created = await invite(admin, phone, role_ids=roles)
        assert created.status_code == 201, created.text
        membership = created.json()["membership_id"]
        await app.runtime.sms.drain()
        assert fake_sms.last(phone).params["link"].startswith(f"https://{tenant_a.ref.slug}.hesab.example/invitation/")
        assert status_of(db, membership) == "invited"
        invitation, token = await link_for(app, phone)
        assert token not in created.text
        assert invitation == created.json()["id"]
        accept = f"/core/members/invitations/{invitation}/accept"

        guest = await app.browser(tenant_a.ref)
        assert (await guest.post(accept, {"token": token})).status_code == 401  # پیوند به‌تنهایی بس نیست
        entered = await prove(app, guest, phone, token)
        assert entered.status_code == 200, entered.text
        assert (await guest.get("/me")).json()["tenant"] is None
        assert status_of(db, membership) == "invited"
        before = guest.token
        joined = await guest.post(accept, {"token": token, "display_name": "مهمان"})
        assert joined.status_code == 200, joined.text
        assert joined.json()["membership_id"] == membership
        assert guest.token != before  # نشست با تغییر دسترسی می‌چرخد
        assert (await guest.get("/me")).json()["tenant"]["membership_id"] == membership
        again = await guest.post(accept, {"token": token})
        assert (again.status_code, again.json()["code"]) == (409, "core.member.invitation_invalid")
    granted = "SELECT role_id::text FROM core.role_assignment WHERE membership_id = %s AND revoked_at IS NULL"
    assert value(db, granted, membership) == roles[0]
    names = "SELECT string_agg(event_type, ',' ORDER BY event_type) FROM core.outbox_event WHERE aggregate_id = %s"
    recorded = str(value(db, names, UUID(membership)))
    assert "core.member.invited" in recorded
    assert "core.member.joined" in recorded


@pytest.mark.inv("INV-IAM-15")
async def test_inv_iam_15_a_leaked_link_does_not_let_someone_else_in(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    """کسی که پیوند را دیده نه با حساب خودش عضو می‌شود و نه با شمارهٔ خودش کد می‌گیرد."""
    members_can(MANAGE)
    boss, phone, thief = person(db, tenant_a, owner=True), fake_mobile(), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        membership = (await invite(admin, phone)).json()["membership_id"]
        invitation, token = await link_for(app, phone)
        accept = f"/core/members/invitations/{invitation}/accept"
        mallory = await sign_in(app, tenant_a, thief)
        refused = await mallory.post(accept, {"token": token})
        assert (refused.status_code, refused.json()["code"]) == (403, "core.member.not_invitee")
        asked = await mallory.post("/auth/otp/request", {"purpose": "invitation", "token": token})
        assert asked.status_code == 202
        await app.runtime.sms.drain()
        assert [m.to for m in fake_sms.sent if m.pattern != "invitation"][-1] == phone  # کد به شمارهٔ دعوت می‌رود
        wrong_id = await mallory.post(f"/core/members/invitations/{uuid4()}/accept", {"token": token})
        assert wrong_id.json()["code"] == "core.member.invitation_invalid"
    assert status_of(db, membership) == "invited"


async def test_an_invitation_of_another_workspace_does_not_exist_here(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    members_can: Allow,
) -> None:
    members_can(MANAGE)
    boss, phone = person(db, tenant_a, owner=True), fake_mobile()
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        await invite(admin, phone)
        invitation, token = await link_for(app, phone)
        stranger = await app.browser(tenant_b.ref)
        asked = await stranger.post("/auth/otp/request", {"purpose": "invitation", "token": token})
        assert (asked.status_code, asked.json()["code"]) == (409, "core.member.invitation_invalid")
        here = await app.browser(tenant_a.ref)
        assert (await prove(app, here, phone, token)).status_code == 200
        user = (await here.get("/me")).json()["id"]
        carried = await app.browser(tenant_b.ref)
        carried.cookies = dict(here.cookies)
        accepted = await carried.post(f"/core/members/invitations/{invitation}/accept", {"token": token})
        assert accepted.status_code in {404, 409}
        count = "SELECT count(*) FROM core.tenant_membership WHERE tenant_id = %s AND user_id = %s"
        assert value(db, count, tenant_b.id, user) == 0


async def test_one_invitation_joins_once_under_concurrency(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can({*MANAGE, "core.role.assign"})
    boss, phone = person(db, tenant_a, owner=True), fake_mobile()
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        created = await invite(admin, phone, role_ids=[str(role(db, tenant_a, "accountant"))])
        invitation, token = await link_for(app, phone)
        guests = []
        for _ in range(4):
            guest = await app.browser(tenant_a.ref)
            assert (await prove(app, guest, phone, token)).status_code == 200
            guests.append(guest)
        path = f"/core/members/invitations/{invitation}/accept"
        body = {"token": token, "display_name": "مهمان"}
        answers = await race(4, lambda n: guests[n].post(path, body))
    assert sorted(getattr(a, "status_code", 0) for a in answers) == [200, 409, 409, 409]
    count = "SELECT count(*) FROM core.role_assignment WHERE membership_id = %s"
    assert value(db, count, created.json()["membership_id"]) == 1


async def test_an_invitation_ends_with_its_time_its_successor_and_its_author(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can(MANAGE)
    boss, helper = person(db, tenant_a, owner=True), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin, assistant = await sign_in(app, tenant_a, boss), await sign_in(app, tenant_a, helper)
        guest = await app.browser(tenant_a.ref)

        async def dead(token: str) -> bool:
            asked = await guest.post("/auth/otp/request", {"purpose": "invitation", "token": token})
            return asked.status_code == 409

        phone = fake_mobile()
        await invite(admin, phone)
        first_id, first = await link_for(app, phone)
        assert not await dead(first)
        await invite(admin, phone)
        second_id, second = await link_for(app, phone)
        assert first_id != second_id
        assert await dead(first)
        assert not await dead(second)
        ttl = "SELECT expires_at - created_at FROM core.membership_invitation WHERE id = %s"
        assert value(db, ttl, second_id) == timedelta(days=7)
        with db.admin() as conn:
            conn.execute("SET session_replication_role = replica")
            conn.execute("UPDATE core.membership_invitation SET expires_at = now() WHERE id = %s", (second_id,))
        assert await dead(second)

        friend = fake_mobile()
        await invite(assistant, friend)
        _, planted = await link_for(app, friend)
        suspended = await admin.patch(f"/core/members/{helper.membership_id}", {"status": "suspended"}, version=1)
        assert suspended.status_code == 200, suspended.text
        assert await dead(planted)  # مدیر کنارگذاشته‌شده با دعوتی که از پیش فرستاده برنمی‌گردد


async def test_inviting_an_active_or_malformed_number(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can(MANAGE)
    boss, colleague = person(db, tenant_a, owner=True), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        active = await invite(admin, colleague.phone)
        assert (active.status_code, active.json()["code"]) == (409, "core.member.already_member")
        malformed = await invite(admin, "0212345")
        assert [e["pointer"] for e in malformed.json()["errors"]] == ["/phone"]
        helper = await sign_in(app, tenant_a, person(db, tenant_a))
        ungranted = await invite(helper, fake_mobile(), role_ids=[str(uuid4())])
        assert ungranted.status_code == 403  # بی مجوز core.role.assign نقشی همراه دعوت نمی‌رود


async def test_only_an_owner_hands_out_the_role_with_every_permission(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can({*MANAGE, "core.role.assign"})
    helper = person(db, tenant_a)
    everything = value(db, "SELECT id FROM core.role WHERE tenant_id = %s AND grants_all", tenant_a.id)
    assert everything is not None
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        assistant = await sign_in(app, tenant_a, helper)
        refused = await invite(assistant, fake_mobile(), role_ids=[str(everything)])
        assert refused.json()["code"] == "core.member.role_not_grantable"
        foreign = await invite(assistant, fake_mobile(), role_ids=[str(uuid4())])
        assert foreign.json()["code"] == "core.member.role_not_grantable"


async def test_repeating_an_invitation_with_its_key_sends_one_message(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can(MANAGE)
    boss, phone = person(db, tenant_a, owner=True), fake_mobile()
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        body, headers = {"phone": phone, "display_name": "همکار"}, {"Idempotency-Key": str(uuid4())}
        first = await admin.post("/core/members/invitations", body, headers=headers)
        second = await admin.post("/core/members/invitations", body, headers=headers)
        assert (first.status_code, second.status_code) == (201, 201)
        assert first.json() == second.json()
        await app.runtime.sms.drain()
    assert len([m for m in fake_sms.sent if m.pattern == "invitation"]) == 1


# ---------------------------------------------------------------- دیدن اعضا


@pytest.mark.inv("INV-TEN-09")
async def test_inv_ten_09_nothing_of_another_workspace_is_visible(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    members_can: Allow,
) -> None:
    members_can(MANAGE)
    shared, theirs = person(db, tenant_a, "مشترک"), person(db, tenant_b, "دیگری")
    other_side = enter(db, tenant_b, shared.user_id)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, shared)
        listed = (await browser.get("/core/members?limit=200")).json()["data"]
        ids = {m["id"] for m in listed}
        assert str(shared.membership_id) in ids
        assert not ids & {str(other_side), str(theirs.membership_id)}
        assert str(tenant_b.id) not in repr(listed)
        for foreign in (other_side, theirs.membership_id):
            for change in ({"status": "suspended"}, {"status": "removed"}, {"ownership": "grant"}):
                answered = await browser.patch(f"/core/members/{foreign}", change, version=1)
                expected = 403 if "ownership" in change else 404  # مالکیت را اول از کنشگر می‌پرسد
                assert answered.status_code == expected, answered.text
            assert (await browser.call("PUT", f"/core/members/{foreign}/pin", {"pin": "4826"})).status_code == 404
    assert status_of(db, other_side) == status_of(db, theirs.membership_id) == "active"


@pytest.mark.inv("INV-IAM-15")
async def test_inv_iam_15_an_invited_member_has_no_name_and_no_other_workspaces(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    members_can: Allow,
) -> None:
    """پاسخ دعوت کسی که حساب دارد و کسی که ندارد یکی است؛ مدیر از راه دعوت نمی‌فهمد شماره کجا عضو است."""
    members_can(MANAGE)
    boss, known, unknown = person(db, tenant_a, owner=True), person(db, tenant_b, "شناخته‌شده"), fake_mobile()
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        for phone in (known.phone, unknown):
            assert (await invite(admin, phone)).status_code == 201
        rows = (await admin.get("/core/members?status=invited")).json()["data"]
        assert {m["phone"] for m in rows} == {known.phone, unknown}
        shapes = [{k: v for k, v in m.items() if k not in {"id", "phone", "created_at"}} for m in rows]
        assert shapes[0] == shapes[1]
        assert (shapes[0]["display_name"], shapes[0]["user_id"]) == (None, None)
        # حذف‌شدهٔ پیش از پذیرش هم هویتش را نشان نمی‌دهد
        for row in rows:
            gone = await admin.patch(f"/core/members/{row['id']}", {"status": "removed"}, version=row["row_version"])
            assert gone.status_code == 200, gone.text
            assert gone.json()["display_name"] is None
            assert gone.json()["phone"] is None


async def test_contact_details_are_masked_without_their_permission(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    who = person(db, tenant_a, "پوشیده")
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who, strong=False)
        members_can({"core.member.read"})
        masked = await browser.get("/core/members")
        assert who.phone not in masked.text
        row = next(m for m in masked.json()["data"] if m["id"] == str(who.membership_id))
        assert row["contact_masked"] is True
        assert row["phone"] == f"****{who.phone[-4:]}"
        members_can({"core.member.read", "core.member.contact.read"})
        full = next(m for m in (await browser.get("/core/members")).json()["data"] if m["id"] == str(who.membership_id))
        assert (full["phone"], full["contact_masked"], full["display_name"]) == (who.phone, False, "کاربر پوشیده")


async def test_the_list_cannot_be_searched_by_contact(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can({"core.member.read"})
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who, strong=False)
        for query in (f"phone={who.phone}", "phone[gte]=0912", "sort=phone", "sort=display_name", "display_name=x"):
            assert (await browser.get(f"/core/members?{query}")).status_code in {400, 422}, query
        first = (await browser.get("/core/members?limit=1")).json()
        assert len(first["data"]) == 1
        second = (await browser.get(f"/core/members?limit=1&cursor={first['page']['next_cursor']}")).json()
        assert first["data"][0]["id"] != second["data"][0]["id"]


async def test_every_member_route_needs_its_permission(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can({"core.role.read"})
    who, target = person(db, tenant_a), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who)
        member = f"/core/members/{target.membership_id}"
        answers = [
            await browser.get("/core/members"),
            await invite(browser, fake_mobile()),
            await browser.patch(member, {"status": "suspended"}, version=1),
            await browser.call("PUT", f"{member}/pin", {"pin": "4826"}),
        ]
    assert [(a.status_code, a.json()["code"]) for a in answers] == [(403, "core.auth.forbidden")] * 4


# ---------------------------------------------------------------- وضعیت


async def test_a_critical_change_needs_a_fresh_second_factor(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can(MANAGE)
    admin, target = person(db, tenant_a), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, admin)
        app.age_second_factor(db, admin)
        path = f"/core/members/{target.membership_id}"
        asked = await browser.patch(path, {"status": "suspended"}, version=1)
        assert (asked.status_code, asked.json()["code"]) == (401, "core.auth.mfa_step_up_required")
        await app.step_up(browser, admin)
        assert (await browser.patch(path, {"status": "suspended"}, version=1)).status_code == 200
        app.age_second_factor(db, admin)
        old = await browser.patch(path, {"status": "active"}, version=2)
        assert old.json()["code"] == "core.auth.mfa_step_up_required"


async def test_suspending_closes_the_workspace_and_removing_ends_every_right(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    members_can: Allow,
) -> None:
    members_can(MANAGE)
    boss, target = person(db, tenant_a, owner=True), person(db, tenant_a)
    enter(db, tenant_b, target.user_id)
    execute(
        db,
        "INSERT INTO core.role_assignment (tenant_id, membership_id, role_id, granted_by) VALUES (%s, %s, %s, %s)",
        tenant_a.id,
        target.membership_id,
        role(db, tenant_a, "accountant"),
        boss.user_id,
    )
    path = f"/core/members/{target.membership_id}"
    active_roles = "SELECT count(*) FROM core.role_assignment WHERE membership_id = %s AND revoked_at IS NULL"
    assert value(db, active_roles, target.membership_id) == 2
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin, member = await sign_in(app, tenant_a, boss), await sign_in(app, tenant_a, target)
        elsewhere = await sign_in(app, tenant_b, target)
        assert (await member.get("/core/members")).status_code == 200
        stale = await admin.patch(path, {"status": "suspended"}, version=7)
        assert (stale.status_code, stale.json()["code"]) == (412, "core.concurrency.stale")
        assert (await admin.patch(path, {"status": "suspended"}, version=1)).json()["status"] == "suspended"
        assert (await member.get("/core/members")).status_code == 404  # همان لحظه، نه ۳۰ ثانیه بعد
        assert (await member.get("/me")).status_code == 200  # حساب خودش بسته نشده است
        assert (await elsewhere.get("/core/members")).status_code == 200
        assert (await (await app.browser(tenant_a.ref)).login(target)).status_code == 401
        assert value(db, active_roles, target.membership_id) == 2
        assert (await admin.patch(path, {"status": "suspended"}, version=2)).json()["code"] == (
            "core.state.invalid_transition"
        )
        assert (await admin.patch(path, {"status": "active"}, version=2)).json()["status"] == "active"
        assert (await member.get("/core/members")).status_code == 200
        assert (await admin.patch(path, {"status": "removed"}, version=3)).json()["status"] == "removed"
        assert (await member.get("/core/members")).status_code == 404
        assert value(db, active_roles, target.membership_id) == 0
        assert (await admin.patch(path, {"status": "active"}, version=4)).status_code == 409
        # دعوت دوباره همان عضویت را از صفر باز می‌کند
        back = await invite(admin, target.phone)
        assert back.json()["membership_id"] == str(target.membership_id)
        assert status_of(db, target.membership_id) == "invited"
        assert value(db, active_roles, target.membership_id) == 0
        direct = await admin.patch(path, {"status": "active"}, version=5)  # به‌جای خودش کسی نمی‌پذیرد
        assert direct.json()["code"] == "core.state.invalid_transition"


# ---------------------------------------------------------------- مالکیت


async def leaving(
    browsers: Sequence[Browser], people: Sequence[Person], versions: Sequence[int], change: dict[str, str], n: int
) -> httpx.Response:
    return await browsers[n].patch(f"/core/members/{people[n].membership_id}", change, version=versions[n])


@pytest.mark.inv("INV-IAM-07")
async def test_inv_iam_07_two_owners_leaving_together_leave_one_behind(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    """هر دو مالک هم‌زمان می‌روند، چند بار: همیشه دست‌کم یکی می‌ماند و بازنده خطای روشن می‌گیرد."""
    members_can(MANAGE)
    first, second = person(db, tenant_a, owner=True), person(db, tenant_a, owner=True)
    # مالک آمادهٔ مستأجر کنار می‌رود تا فقط این دو بمانند
    execute(
        db,
        "UPDATE core.tenant_membership SET is_owner = false WHERE id = %s",
        owner_membership(db, tenant_a),
    )
    owners = "SELECT count(*) FROM core.tenant_membership WHERE tenant_id = %s AND is_owner AND status = 'active'"
    version = "SELECT row_version FROM core.tenant_membership WHERE id = %s"
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        people = (first, second)
        for change in ({"ownership": "revoke"}, {"status": "removed"}, {"status": "suspended"}):
            browsers = [await sign_in(app, tenant_a, who) for who in people]
            versions = [value(db, version, who.membership_id) for who in people]

            leave = partial(leaving, browsers, people, versions, change)
            answers = [a for a in await race(2, leave) if isinstance(a, httpx.Response)]
            assert len(answers) == 2
            assert sorted(a.status_code for a in answers) == [200, 409], [a.text for a in answers]
            assert [a.json()["code"] for a in answers if a.status_code == 409] == ["core.member.last_owner"]
            assert value(db, owners, tenant_a.id) == 1
            with db.admin() as conn:  # هر دو دوباره مالک فعال می‌شوند
                conn.execute("SET session_replication_role = replica")
                conn.execute(
                    "UPDATE core.tenant_membership SET is_owner = true, status = 'active',"
                    " row_version = row_version + 1 WHERE id = ANY(%s)",
                    ([who.membership_id for who in people],),
                )
            for who in people:
                assign(db, tenant_a, who.membership_id, "owner")
            app.uncached()


@pytest.mark.inv("INV-IAM-07")
async def test_inv_iam_07_the_last_owner_cannot_leave(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can(MANAGE)
    boss = person(db, tenant_a, owner=True)
    execute(db, "UPDATE core.tenant_membership SET is_owner = false WHERE id = %s", owner_membership(db, tenant_a))
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, boss)
        path, version = f"/core/members/{boss.membership_id}", 2
        for change in ({"ownership": "revoke"}, {"status": "removed"}, {"status": "suspended"}):
            answered = await browser.patch(path, change, version=version)
            assert (answered.status_code, answered.json()["code"]) == (409, "core.member.last_owner"), answered.text
        assert (await browser.patch(path, {"ownership": "transfer"}, version=version)).status_code == 409


@pytest.mark.inv("INV-IAM-15")
async def test_inv_iam_15_only_an_owner_decides_who_owns(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can(MANAGE)
    boss, helper, heir = person(db, tenant_a, owner=True), person(db, tenant_a), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        assistant = await sign_in(app, tenant_a, helper)
        for who in (helper, heir):  # مدیر نه خودش را مالک می‌کند و نه دیگری را
            taken = await assistant.patch(f"/core/members/{who.membership_id}", {"ownership": "grant"}, version=1)
            assert (taken.status_code, taken.json()["code"]) == (403, "core.member.owner_grant_forbidden")
        for change in ({"status": "suspended"}, {"status": "removed"}):
            hit = await assistant.patch(f"/core/members/{boss.membership_id}", change, version=2)
            assert hit.json()["code"] == "core.member.owner_protected"

        owner = await sign_in(app, tenant_a, boss)
        path = f"/core/members/{heir.membership_id}"
        assert (await owner.patch(path, {"ownership": "revoke"}, version=1)).status_code == 409  # مالک نیست
        assert (await owner.patch(path, {"ownership": "transfer"}, version=9)).status_code == 412
        done = await owner.patch(path, {"ownership": "transfer"}, version=1)
        assert done.json()["is_owner"] is True
        flags = "SELECT is_owner FROM core.tenant_membership WHERE id = %s"
        assert value(db, flags, boss.membership_id) is False
        assert value(db, flags, heir.membership_id) is True
        # مالک تازه همان لحظه باید عامل دوم داشته باشد؛ مالک پیشین دیگر مالکیت نمی‌دهد
        again = await owner.patch(f"/core/members/{helper.membership_id}", {"ownership": "grant"}, version=1)
        assert again.json()["code"] == "core.auth.forbidden"  # نقش «همهٔ مجوزها» با مالکیت رفت
        assign(db, tenant_a, boss.membership_id, new_role(db, tenant_a, *MANAGE))
        again = await owner.patch(f"/core/members/{helper.membership_id}", {"ownership": "grant"}, version=1)
        assert again.json()["code"] == "core.member.owner_grant_forbidden"


async def test_ownership_never_goes_to_a_service_account_or_a_guest(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can({*MANAGE, "core.api_key.manage"})
    boss = person(db, tenant_a, owner=True)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        owner = await sign_in(app, tenant_a, boss)
        robot = await owner.post("/core/service-accounts", {"display_name": "یکپارچه‌سازی"})
        assert robot.status_code == 201, robot.text
        guest = await invite(owner, fake_mobile())
        members = {m["id"]: m for m in (await owner.get("/core/members")).json()["data"]}
        service = next(m for m in members.values() if m["kind"] == "service")
        for member in (service, members[guest.json()["membership_id"]]):
            answered = await owner.patch(
                f"/core/members/{member['id']}", {"ownership": "grant"}, version=member["row_version"]
            )
            assert answered.json()["code"] == "core.state.invalid_transition"


async def test_a_body_with_two_changes_or_none_is_refused(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    members_can(MANAGE)
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who, strong=False)
        path = f"/core/members/{who.membership_id}"
        for body in ({}, {"status": "active", "ownership": "grant"}, {"status": "invited"}, {"is_owner": True}):
            assert (await browser.patch(path, body, version=1)).status_code == 422, body
        no_version = await browser.call("PATCH", path, {"status": "suspended"})
        assert no_version.json()["code"] == "core.concurrency.precondition_required"
        assert (await browser.login(who, PASSWORD)).status_code == 200
