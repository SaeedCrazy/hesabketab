"""ردپای هر کار هویت: ردیف ممیزی، رویداد بیرونی و رخداد امنیتی، مو به مو."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, get_args
from uuid import UUID, uuid4

import httpx
import pytest
from tests.support.database import Database
from tests.support.identity import (
    MANAGE,
    Browser,
    enrol,
    enter,
    events,
    execute,
    invite,
    join,
    person,
    role,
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
    set_pin,
    working_till,
)
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant, fake_mobile

from hesabketab.core.api.identity_me import SecurityEvent
from hesabketab.kernel.security.local_keys import KekState, LocalKeyManager
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

type Trace = tuple[str, str, str, dict[str, Any]]  # نام، نوع منبع، شناسهٔ منبع، جزئیات


class Trail:
    """آنچه از بار پیش تا حالا نوشته شده است."""

    def __init__(self, db: Database, tenant: SeedTenant) -> None:
        self.db = db
        self.tenant = tenant
        self._audited = self._sent = 0
        self.skip()

    def skip(self) -> None:
        """آنچه تا این‌جا نوشته شده موضوع سنجش بعدی نیست."""
        self.audits()
        self.events()

    def audits(self) -> list[Trace]:
        found = self._read(
            "SELECT seq, action, resource_type, resource_id, details, reason FROM core.audit_log"
            " WHERE tenant_id = %s AND seq > %s ORDER BY seq",
            self._audited,
        )
        self._audited = found[-1][0] if found else self._audited
        return [
            (action, kind, str(id_), json.loads(details) | ({"reason": reason} if reason else {}))
            for _, action, kind, id_, details, reason in found
        ]

    def events(self) -> list[Trace]:
        found = self._read(
            "SELECT seq, event_type, aggregate_type, aggregate_id, payload FROM core.outbox_event"
            " WHERE tenant_id = %s AND seq > %s ORDER BY seq",
            self._sent,
        )
        self._sent = found[-1][0] if found else self._sent
        return [(name, kind, str(id_), payload) for _, name, kind, id_, payload in found]

    def _read(self, sql: str, after: int) -> list[Any]:
        with self.db.admin() as conn:
            return conn.execute(sql, (self.tenant.id, after)).fetchall()


def nothing_ended(**ended: list[str]) -> dict[str, list[str]]:
    return {"ended_invitation_ids": [], "ended_role_assignment_ids": [], "ended_api_key_ids": [], **ended}


async def new_key(browser: Browser) -> httpx.Response:
    expires_at = (datetime.now(UTC) + timedelta(days=30)).isoformat()  # noqa: TID251 — سقف ۴۰۰ روز با ساعت پایگاه سنجیده می‌شود
    body = {"name": "گزارش شبانه", "permissions": ["core.member.read"], "expires_at": expires_at}
    return await browser.post("/core/api-keys", body, headers={"Idempotency-Key": str(uuid4())})


class Seen:
    """رخدادهای امنیتی تازهٔ یک کاربر؛ همه باید کسب‌وکاری را که در آن رخ داده‌اند بنویسند."""

    def __init__(self, db: Database, tenant: SeedTenant, user_id: UUID) -> None:
        self.db = db
        self.tenant = tenant
        self.user_id = user_id
        self._known: set[UUID] = set()
        self.news()

    def news(self, tenant: SeedTenant | None = None) -> list[tuple[str, dict[str, Any]]]:
        with self.db.admin() as conn:
            found: list[Any] = conn.execute(
                "SELECT id, event, details, context_tenant_id FROM core.auth_event WHERE user_id = %s ORDER BY id",
                (self.user_id,),
            ).fetchall()
        fresh = [row for row in found if row[0] not in self._known]
        self._known |= {row[0] for row in fresh}
        assert {row[3] for row in fresh} <= {(tenant or self.tenant).id}
        return [(event, details) for _, event, details, _ in fresh]


async def test_an_invitation_leaves_its_exact_trace(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Any
) -> None:
    """شمارهٔ موبایل در هیچ ردیفی نیست و هویت دعوت‌شده تا پذیرش نه در ممیزی است و نه در رویداد."""
    allow_permissions({*MANAGE, "core.role.assign"})
    boss, phone, accountant = person(db, tenant_a, owner=True), fake_mobile(), str(role(db, tenant_a, "accountant"))
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        trail = Trail(db, tenant_a)
        invited = (await invite(admin, phone, role_ids=[accountant])).json()
        invitation, member = invited["id"], invited["membership_id"]
        about = ("core.member", member)
        given = {"invitation_id": invitation, "role_ids": [accountant]}
        assert trail.audits() == [("core.member.invited", *about, given)]
        assert trail.events() == [("core.member.invited", *about, {"membership_id": member})]

        browser, _ = await join(app, tenant_a, phone)
        user = (await browser.get("/me")).json()["id"]
        assignment = value(db, "SELECT id::text FROM core.role_assignment WHERE membership_id = %s", member)
        given = {"invitation_id": invitation, "role_assignment_ids": [assignment]}
        assert trail.audits() == [("core.member.joined", *about, given)]
        assert trail.events() == [
            ("core.member.joined", *about, {"membership_id": member, "user_id": user}),
            ("core.authz.changed", *about, {"scope": "membership", "ids": [member]}),
        ]

        # دعوتی که پیش از پذیرش پس گرفته می‌شود: رویداد نمی‌گوید شماره از آن چه کسی بود
        other = (await invite(admin, fake_mobile())).json()
        member, about = other["membership_id"], ("core.member", other["membership_id"])
        trail.skip()
        assert (await admin.patch(f"/core/members/{member}", {"status": "removed"}, version=1)).status_code == 200
        ended = nothing_ended(ended_invitation_ids=[other["id"]])
        assert trail.audits() == [("core.member.removed", *about, {"status": ["invited", "removed"], **ended})]
        assert trail.events() == [
            ("core.authz.changed", *about, {"scope": "membership", "ids": [member]}),
            ("core.member.removed", *about, {"membership_id": member, "user_id": None}),
        ]
    assert value(db, "SELECT count(*) FROM core.audit_log WHERE details LIKE %s", f"%{phone[1:]}%") == 0


async def test_every_change_of_a_member_leaves_its_exact_trace(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Any
) -> None:
    allow_permissions({*MANAGE, "core.role.assign", "core.api_key.manage"})
    boss, member = person(db, tenant_a, owner=True), person(db, tenant_a)
    about = ("core.member", str(member.membership_id))
    whose = {"membership_id": str(member.membership_id), "user_id": str(member.user_id)}
    authz = ("core.authz.changed", *about, {"scope": "membership", "ids": [str(member.membership_id)]})
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)

        async def patch(**change: str) -> None:
            trail.skip()
            version = value(db, "SELECT row_version FROM core.tenant_membership WHERE id = %s", member.membership_id)
            answer = await admin.patch(f"/core/members/{member.membership_id}", change, version=version)
            assert answer.status_code == 200, answer.text

        trail = Trail(db, tenant_a)
        sent = (await invite(await sign_in(app, tenant_a, member), fake_mobile())).json()["id"]
        await patch(status="suspended")
        details = {"status": ["active", "suspended"], **nothing_ended(ended_invitation_ids=[sent])}
        assert trail.audits() == [("core.member.suspended", *about, details)]
        assert trail.events() == [authz, ("core.member.suspended", *about, whose)]
        await patch(status="active")
        assert trail.audits() == [("core.member.reactivated", *about, {"status": ["suspended", "active"]})]
        assert trail.events() == [authz, ("core.member.joined", *about, whose)]
        await patch(ownership="grant")
        assert trail.audits() == [("core.member.ownership_granted", *about, {"is_owner": [False, True]})]
        assert trail.events() == [authz]
        await patch(ownership="revoke")
        assert trail.audits() == [("core.member.ownership_revoked", *about, {"is_owner": [True, False]})]
        assert trail.events() == [authz]

        # هر سه چیزی که حذف می‌برد: دعوت، نقش و کلید
        member_browser = await sign_in(app, tenant_a, member)
        sent = (await invite(member_browser, fake_mobile())).json()["id"]
        key = (await new_key(member_browser)).json()["id"]
        assignment = str(uuid4())
        execute(
            db,
            "INSERT INTO core.role_assignment (id, tenant_id, membership_id, role_id, granted_by)"
            " VALUES (%s, %s, %s, %s, %s)",
            assignment,
            tenant_a.id,
            member.membership_id,
            role(db, tenant_a, "accountant"),
            boss.user_id,
        )
        await patch(status="removed")
        ended = nothing_ended(
            ended_invitation_ids=[sent], ended_role_assignment_ids=[assignment], ended_api_key_ids=[key]
        )
        assert trail.audits() == [("core.member.removed", *about, {"status": ["active", "removed"], **ended})]
        assert trail.events() == [authz, ("core.member.removed", *about, whose)]


async def test_a_transfer_of_ownership_is_written_for_both_sides(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Any
) -> None:
    allow_permissions(MANAGE)
    boss, heir = person(db, tenant_a, owner=True), person(db, tenant_a)
    given, taken = str(heir.membership_id), str(boss.membership_id)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        trail = Trail(db, tenant_a)
        assert (await admin.patch(f"/core/members/{given}", {"ownership": "transfer"}, version=1)).status_code == 200
    assert trail.audits() == [
        ("core.member.ownership_granted", "core.member", given, {"is_owner": [False, True]}),
        ("core.member.ownership_transferred", "core.member", taken, {"to_membership_id": given}),
    ]
    assert trail.events() == [
        ("core.authz.changed", "core.member", id_, {"scope": "membership", "ids": [id_]}) for id_ in (given, taken)
    ]


async def test_keys_and_service_accounts_leave_their_exact_trace(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Any
) -> None:
    allow_permissions({"core.api_key.manage", "core.member.read", "core.role.assign"})
    who, accountant = person(db, tenant_a), str(role(db, tenant_a, "accountant"))
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who)
        trail = Trail(db, tenant_a)
        created = (await new_key(browser)).json()
        about, reads = ("core.api_key", created["id"]), ["core.member.read"]
        details = {"user_id": str(who.user_id), "permissions": reads}
        assert trail.audits() == [("core.api_key.created", *about, details)]
        for _ in range(2):  # ابطال دوباره چیزی را عوض نمی‌کند، پس ردیف هم ندارد
            assert (await browser.post(f"/core/api-keys/{created['id']}/revoke")).status_code == 200
        assert trail.audits() == [("core.api_key.revoked", *about, {})]
        assert trail.events() == []

        body = {"display_name": "اتصال فروشگاه", "role_ids": [accountant]}
        robot = (await browser.post("/core/service-accounts", body)).json()
        about = ("core.member", robot["membership_id"])
        details = {"user_id": robot["id"], "role_ids": [accountant]}
        assert trail.audits() == [("core.service_account.created", *about, details)]
        assert trail.events() == [
            ("core.member.joined", *about, {"membership_id": robot["membership_id"], "user_id": robot["id"]}),
            ("core.authz.changed", *about, {"scope": "membership", "ids": [robot["membership_id"]]}),
        ]


@pytest.mark.parametrize("end", ["revoked", "lost"])
async def test_a_device_leaves_its_exact_trace(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Any, end: str
) -> None:
    allow_permissions(CASHIER)
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser, client = await sign_in(app, tenant_a, who, strong=False), await app.native(tenant_a.ref, "pos")
        trail = Trail(db, tenant_a)
        made = (await register(browser, tenant_a)).json()
        about = ("core.device", made["id"])
        assert trail.audits() == [("core.device.created", *about, {"kind": "pos"})]
        assert trail.events() == []
        activation = enrolment(made["enrollment_code"], DeviceKey("ecdsa_p256"))
        assert (await client.post(f"/core/devices/{made['id']}/enroll", activation)).status_code == 200
        facts = {"device_id": made["id"], "kind": "pos", "branch_id": str(tenant_a.branch_id)}
        assert trail.audits() == [("core.device.activated", *about, {"key_alg": "ecdsa_p256"})]
        assert trail.events() == [("core.device.activated", *about, facts)]
        body = {"status": end, "reason": "گوشی جا مانده است"}
        assert (await browser.post(f"/core/devices/{made['id']}/revoke", body)).status_code == 200
        assert trail.audits() == [(f"core.device.{end}", *about, {"reason": body["reason"]})]
        assert trail.events() == [("core.device.revoked", *about, {**facts, "status": end})]
        # شرکت و شعبه در خود ردیف ممیزی است تا گزارش شعبه آن را ببیند
        where = "SELECT count(*) FROM core.audit_log WHERE resource_id = %s AND company_id = %s AND branch_id = %s"
        assert value(db, where, made["id"], tenant_a.company_id, tenant_a.branch_id) == 3


async def test_a_new_pin_is_audited_and_never_shown(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Any
) -> None:
    allow_permissions(CASHIER)
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who, strong=False)
        trail = Trail(db, tenant_a)
        assert (await set_pin(browser, who, "1111")).status_code == 422
        assert trail.audits() == []
        assert (await set_pin(browser, who)).status_code == 204
        assert trail.audits() == [("core.member.pin_set", "core.member", str(who.membership_id), {})]
        assert trail.events() == []


# ---------------------------------------------------------------- رخدادهای امنیتی حساب


async def test_every_way_in_and_out_is_a_security_event(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    enter(db, tenant_b, who.user_id)
    login = {"factor": "otp_sms"}
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        seen = Seen(db, tenant_a, who.user_id)
        browser = await app.browser(tenant_a.ref)
        assert (await browser.login(who, "رمز نادرست است")).status_code == 401
        assert seen.news() == [("login_failed", {})]
        assert (await browser.login(who)).status_code == 200
        assert seen.news() == [("login_succeeded", {"amr": ["pwd"]})]
        asked = await browser.post("/auth/otp/request", {"purpose": "mfa"})
        right = await app.code_for(who.phone)
        assert seen.news() == [("otp_sent", {"purpose": "step_up"})]
        body = {"method": "otp_sms", "challenge": asked.json()["challenge"]}
        wrong = f"{(int(right) + 1) % 1_000_000:06d}"
        assert (await browser.post("/auth/mfa/verify", {**body, "code": wrong})).status_code == 401
        assert seen.news() == [("mfa_failed", {**login, "counted": False})]
        assert (await browser.post("/auth/mfa/verify", {**body, "code": right})).status_code == 200
        assert seen.news() == [("mfa_succeeded", login)]

        there = await app.browser(tenant_b.ref)
        moved = (await browser.post("/auth/switch-tenant", {"tenant_id": str(tenant_b.id)})).json()
        assert seen.news() == []  # هنوز کسی وارد نشده است
        claim = {"handoff_token": moved["handoff_token"]}
        assert (await there.post("/auth/session-handoff", claim)).status_code == 200
        assert seen.news(tenant_b) == [("tenant_selected", {})]
        assert (await there.post("/auth/logout")).status_code == 204
        assert seen.news(tenant_b) == [("session_revoked", {"reason": "logout"})]
        assert (await browser.post("/auth/logout-all")).status_code == 204
        assert seen.news() == [("all_sessions_revoked", {})]

        asked = await browser.post("/auth/otp/request", {"purpose": "login", "phone": who.phone})
        body = {"challenge": asked.json()["challenge"], "code": await app.code_for(who.phone)}
        assert (await browser.post("/auth/otp/verify", body)).status_code == 200
        assert seen.news() == [("otp_sent", {"purpose": "login"}), ("login_succeeded", {"amr": ["otp_sms"]})]


async def test_every_change_of_a_way_in_is_a_security_event(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, tmp_path: Path
) -> None:
    who, fresh = person(db, tenant_a), "Sarv-e Abarkuh 4180"
    totp_keys = LocalKeyManager(bytes(range(32)), KekState(tmp_path / "keks.json"))
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: totp_keys) as app:
        enrolled = await enrol(app, tenant_a, who)
        browser, seen = enrolled.browser, Seen(db, tenant_a, who.user_id)
        assert "totp_enabled" in events(db, who.user_id)
        assert (await browser.post("/auth/recovery-codes")).status_code == 200
        assert seen.news() == [("recovery_codes_replaced", {})]
        # رمزساز تازه وارد شده است؛ خاموش کردن همان نشست را می‌پذیرد
        assert (await browser.call("DELETE", "/auth/totp")).status_code == 204
        assert seen.news() == [("totp_disabled", {})]
        change = {"old_password": who.password, "new_password": fresh}
        assert (await browser.post("/auth/password/change", change)).status_code == 200
        assert seen.news() == [("password_changed", {})]
        other = await app.browser(tenant_a.ref)
        asked = await other.post("/auth/otp/request", {"purpose": "password_reset", "phone": who.phone})
        proof = {"challenge": asked.json()["challenge"], "code": await app.code_for(who.phone)}
        reset = await other.post("/auth/password/reset", {**proof, "new_password": who.password})
        assert reset.status_code == 204, reset.text
        assert seen.news() == [("otp_sent", {"purpose": "password_reset"}), ("password_reset", {})]


async def test_a_recovery_code_has_its_own_event(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, tmp_path: Path
) -> None:
    """صاحب حساب باید فرق «کد بازیابی مصرف شد» و «عامل دوم درست بود» را ببیند: یکی از ده کدش کم شده است."""
    who = person(db, tenant_a)
    totp_keys = LocalKeyManager(bytes(range(32)), KekState(tmp_path / "keks.json"))
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: totp_keys) as app:
        enrolled = await enrol(app, tenant_a, who)
        browser = await app.browser(tenant_a.ref)
        ticket = (await browser.login(who)).json()["mfa_token"]
        seen = Seen(db, tenant_a, who.user_id)
        body = {"mfa_token": ticket, "method": "recovery", "code": enrolled.recovery_codes[0]}
        assert (await browser.post("/auth/mfa/verify", body)).status_code == 200
        assert seen.news() == [
            ("recovery_used", {"factor": "recovery"}),
            ("login_succeeded", {"amr": ["pwd", "recovery"]}),
        ]


async def test_a_seat_at_the_till_is_a_security_event(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Any
) -> None:
    allow_permissions(CASHIER)
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who, strong=False)
        await set_pin(browser, who)
        till, seen = await working_till(app, browser, tenant_a), Seen(db, tenant_a, who.user_id)
        assert (await pin_login(till, who.membership_id, "9517")).status_code == 401
        assert seen.news() == [("pin_failed", {})]
        assert (await pin_login(till, who.membership_id)).status_code == 200
        assert seen.news() == [("pin_succeeded", {})]
    named = "SELECT count(*) FROM core.auth_event WHERE user_id = %s AND device_id = %s"
    assert value(db, named, who.user_id, till.id) == 2


def test_the_api_knows_every_event_the_database_accepts(db: Database) -> None:
    """رخدادی که در `CHECK` هست ولی در پاسخ نیست، فهرست رخدادهای همان کاربر را ۵۰۰ می‌کرد."""
    rule = str(
        value(
            db,
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
            " WHERE conrelid = 'core.auth_event'::regclass AND contype = 'c'"
            " AND strpos(pg_get_constraintdef(oid), 'login_succeeded') > 0",
        )
    )
    accepted = set(re.findall(r"'([a-z_]+)'", rule))
    assert accepted == set(get_args(SecurityEvent))
