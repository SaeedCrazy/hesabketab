"""کلید API و حساب سرویس از راه HTTP (INV-IAM-10، INV-IDEM-03)."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.identity import (
    Browser,
    IdentityApp,
    execute,
    person,
    sign_in,
    signing_in,
    unlimited,
    value,
)
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant

from hesabketab.core.api import identity_keys
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-IAM-10")]

type Allow = Callable[..., object]
KEYS = "core.api_key.manage"
READ = "core.member.read"


def ahead(**span: float) -> str:
    return (datetime.now(UTC) + timedelta(**span)).isoformat()  # noqa: TID251 — سقف ۴۰۰ روز با ساعت پایگاه سنجیده می‌شود


async def make(browser: Browser, **more: object) -> httpx.Response:
    body = {"name": "فروشگاه اینترنتی", "permissions": [READ], "expires_at": ahead(days=30), **more}
    return await browser.post("/core/api-keys", body, headers={"Idempotency-Key": str(uuid4())})


async def ask(app: IdentityApp, tenant: SeedTenant, secret: str, path: str = "/core/members") -> httpx.Response:
    client = await app.native(tenant.ref, "windows")
    client.token = secret
    return await client.get(path)


async def test_inv_iam_10_a_key_works_until_it_is_revoked(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    allow_permissions({KEYS, READ})
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who)
        created = await make(browser)
        assert created.status_code == 201, created.text
        secret, key_id = created.json()["api_key"], created.json()["id"]
        shape = re.fullmatch(r"(hk_test_[a-z2-7]{16})_([a-z2-7]{52})", secret)
        assert shape is not None, secret
        assert created.json()["prefix"] == shape[1]
        assert value(db, "SELECT secret_hash FROM core.api_key WHERE id = %s", key_id) == (
            hashlib.sha256(shape[2].encode()).digest()
        )
        assert (await ask(app, tenant_a, secret)).status_code == 200
        me = await ask(app, tenant_a, secret, "/me")
        assert (me.status_code, me.json()["session"]) == (200, None)
        assert (await ask(app, tenant_b, secret)).status_code in {401, 404}
        for altered in (secret[:-2] + ("aa" if secret[-2:] != "aa" else "bb"), shape[1], f"{shape[1]}_", secret + "x"):
            assert (await ask(app, tenant_a, altered)).status_code == 401, altered
        listed = await browser.get("/core/api-keys")
        assert shape[2] not in listed.text
        assert [k["id"] for k in listed.json()["data"]] == [key_id]
        ended = await browser.post(f"/core/api-keys/{key_id}/revoke")
        assert ended.status_code == 200, ended.text
        assert (await ask(app, tenant_a, secret)).status_code == 401  # همان لحظه، با وجود کش
        again = await browser.post(f"/core/api-keys/{key_id}/revoke")
        assert again.json()["revoked_at"] == ended.json()["revoked_at"]


async def test_inv_iam_10_a_key_lives_at_most_400_days(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions({KEYS, READ})
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a))
        for expires_at in (ahead(days=400, minutes=1), ahead(days=4000), ahead(seconds=-1)):
            refused = await make(browser, expires_at=expires_at)
            assert (refused.status_code, refused.json()["code"]) == (422, "core.api_key.expiry_invalid")
            assert refused.json()["params"] == {"max_days": 400}
        assert (await make(browser, expires_at=ahead(days=400, minutes=-1))).status_code == 201
        assert (await make(browser, expires_at="2027-05-01T00:00:00")).status_code == 422  # بی منطقهٔ زمانی


async def test_inv_iam_10_an_expired_key_or_a_suspended_owner_is_refused(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions({KEYS, READ})
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who)
        first, second = (await make(browser)).json(), (await make(browser)).json()
        with db.admin() as conn:
            conn.execute("SET session_replication_role = replica")
            conn.execute("UPDATE core.api_key SET expires_at = now() WHERE id = %s", (first["id"],))
        assert (await ask(app, tenant_a, first["api_key"])).status_code == 401
        assert (await ask(app, tenant_a, second["api_key"])).status_code == 200
        execute(db, "UPDATE core.tenant_membership SET status = 'suspended' WHERE id = %s", who.membership_id)
        app.uncached()
        assert (await ask(app, tenant_a, second["api_key"])).status_code in {401, 404}


async def test_a_key_works_only_from_its_networks(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions({KEYS, READ})
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a))
        inside = await make(browser, allowed_cidrs=["10.0.0.0/8", "2001:db8::/32"])
        outside = await make(browser, allowed_cidrs=["192.0.2.0/24"])
        assert inside.json()["allowed_cidrs"] == ["10.0.0.0/8", "2001:db8::/32"]
        assert (await ask(app, tenant_a, inside.json()["api_key"])).status_code == 200
        assert (await ask(app, tenant_a, outside.json()["api_key"])).status_code == 401
        assert (await make(browser, allowed_cidrs=["10.0.0.1/8"])).status_code == 422  # بیت‌های میزبان


async def test_a_key_is_not_a_way_to_more_rights(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    allow_permissions({KEYS, READ, "core.member.manage"})
    who, colleague = person(db, tenant_a), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who)
        refused = {
            "not held by the creator": ["core.member.contact.read"],
            "not for service accounts": ["core.member.manage"],
            "unknown": ["core.nothing.manage"],
            "one bad among good": [READ, "core.member.manage"],
        }
        for why, permissions in refused.items():
            answered = await make(browser, permissions=permissions)
            assert answered.json()["code"] == "core.api_key.permission_not_allowed", why
        other = await make(browser, user_id=str(colleague.user_id))  # به نام همکار کلید ساخته نمی‌شود
        assert other.json()["code"] == "core.api_key.owner_invalid"
        there = await sign_in(app, tenant_b, person(db, tenant_b))
        robot = await there.post("/core/service-accounts", {"display_name": "ربات همسایه"})
        assert (await make(browser, user_id=robot.json()["id"])).json()["code"] == "core.api_key.owner_invalid"
        # با کلید، کلید تازه یا کار بحرانی دیگر ساخته نمی‌شود: عامل دوم ندارد
        key = (await make(browser)).json()["api_key"]
        client = await app.native(tenant_a.ref)
        client.token = key
        body = {"name": "x", "permissions": [READ], "expires_at": ahead(days=1)}
        bred = await client.post("/core/api-keys", body, headers={"Idempotency-Key": str(uuid4())})
        assert bred.status_code in {401, 403}, bred.text
        assert (await client.post("/auth/logout-all")).status_code in {401, 403}
        assert (await client.call("PATCH", "/me", {"locale": "en-US"}, headers={"If-Match": '"1"'})).status_code in {
            401,
            403,
        }


async def test_a_service_account_works_only_through_its_key(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions({KEYS, READ, "core.role.assign"})
    role = value(db, "SELECT id FROM core.role WHERE tenant_id = %s AND code = 'accountant'", tenant_a.id)
    everything = value(db, "SELECT id FROM core.role WHERE tenant_id = %s AND grants_all", tenant_a.id)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a))
        body = {"display_name": "اتصال فروشگاه", "role_ids": [str(role)]}
        robot = await browser.post("/core/service-accounts", body)
        assert robot.status_code == 201, robot.text
        user_id, membership_id = robot.json()["id"], robot.json()["membership_id"]
        key = await make(browser, user_id=user_id)
        assert key.status_code == 201, key.text
        me = await ask(app, tenant_a, key.json()["api_key"], "/me")
        assert (me.json()["kind"], me.json()["tenant"]["membership_id"]) == ("service", membership_id)
        granted = "SELECT role_id FROM core.role_assignment WHERE membership_id = %s"
        assert value(db, granted, membership_id) == role
        too_much = await browser.post("/core/service-accounts", {"display_name": "x", "role_ids": [str(everything)]})
        assert too_much.json()["code"] == "core.member.role_not_grantable"
        # حذف حساب سرویس کلیدش را هم می‌برد
        allow_permissions({KEYS, READ, "core.member.manage"})
        gone = await browser.patch(f"/core/members/{membership_id}", {"status": "removed"}, version=1)
        assert gone.status_code == 200, gone.text
        assert (await ask(app, tenant_a, key.json()["api_key"])).status_code == 401
        assert (await make(browser, user_id=user_id)).json()["code"] == "core.api_key.owner_invalid"


async def test_critical_steps_need_a_fresh_second_factor_and_the_permission(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions({KEYS, READ})
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a), strong=False)
        paths: list[tuple[str, dict[str, object] | None]] = [
            ("/core/api-keys", {"name": "x", "permissions": [READ], "expires_at": ahead(days=1)}),
            (f"/core/api-keys/{uuid4()}/revoke", None),
            ("/core/service-accounts", {"display_name": "ربات"}),
        ]
        for expected, code in ((401, "core.auth.mfa_step_up_required"), (403, "core.auth.forbidden")):
            for path, body in paths:
                answered = await browser.post(path, body, headers={"Idempotency-Key": str(uuid4())})
                assert (answered.status_code, answered.json()["code"]) == (expected, code), path
            allow_permissions({READ})
        assert (await browser.get("/core/api-keys")).status_code == 403


async def test_a_key_of_another_workspace_does_not_exist(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    allow_permissions({KEYS, READ})
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        here = await sign_in(app, tenant_a, person(db, tenant_a))
        there = await sign_in(app, tenant_b, person(db, tenant_b))
        foreign = (await make(there)).json()
        missing = await here.post(f"/core/api-keys/{foreign['id']}/revoke")
        assert (missing.status_code, missing.json()["code"]) == (404, "core.resource.not_found")
        assert (await here.get("/core/api-keys")).json()["data"] == []
        assert (await ask(app, tenant_b, foreign["api_key"])).status_code == 200


@pytest.mark.inv("INV-IDEM-03")
async def test_inv_idem_03_a_repeated_request_does_not_show_the_key_again(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions({KEYS, READ})
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a))
        body = {"name": "حسابرس", "permissions": [READ], "expires_at": ahead(days=5)}
        headers = {"Idempotency-Key": str(uuid4())}
        answers = await race(4, lambda _: browser.post("/core/api-keys", body, headers=headers))
        done = [a for a in answers if isinstance(a, httpx.Response) and a.status_code == 201]
        assert done
        later = await browser.post("/core/api-keys", body, headers=headers)
        assert later.status_code == 201
        assert later.json().get("api_key") is None
        shown = [a.json()["api_key"] for a in done if a.json().get("api_key")]
        assert len(shown) == 1  # چند درخواست هم‌زمان یک کلید ساختند و فقط سازنده‌اش آن را دید
        assert {a.json()["id"] for a in done} == {later.json()["id"]}
    assert value(db, "SELECT count(*) FROM core.api_key WHERE tenant_id = %s", tenant_a.id) == 1
    secret = shown[0].rpartition("_")[2]
    kept = "SELECT count(*) FROM core.idempotency_key i WHERE strpos(i::text, %s) > 0"
    assert value(db, kept, secret) == 0
    assert value(db, "SELECT count(*) FROM core.idempotency_key WHERE tenant_id = %s", tenant_a.id) == 1


async def test_a_repeated_request_does_its_work_once(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    """کلید تکرار در مسیرهایی که اختیاری است: شبکه پاسخ را گم کرده و برنامه همان درخواست را دوباره می‌فرستد."""
    allow_permissions({KEYS, READ, "core.member.manage", "core.device.manage"})
    colleague = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a))
        key = (await make(browser)).json()["id"]
        described = {"company_id": str(tenant_a.company_id), "kind": "windows", "name": "رایانهٔ دفتر"}
        device = await browser.post("/core/devices", described, headers={"Idempotency-Key": str(uuid4())})
        steps: list[tuple[str, str, dict[str, object] | None, dict[str, str]]] = [
            ("POST", "/core/service-accounts", {"display_name": "ربات"}, {}),
            ("PATCH", f"/core/members/{colleague.membership_id}", {"status": "suspended"}, {"If-Match": '"1"'}),
            ("POST", f"/core/api-keys/{key}/revoke", None, {}),
            ("POST", f"/core/devices/{device.json()['id']}/revoke", {"reason": "فروخته شد"}, {}),
        ]
        for method, path, body, headers in steps:
            sent = {**headers, "Idempotency-Key": str(uuid4())}
            first = await browser.call(method, path, body, headers=sent)
            again = await browser.call(method, path, body, headers=sent)
            assert first.is_success, first.text
            assert (again.status_code, again.json()) == (first.status_code, first.json()), path
            assert again.headers["Idempotent-Replayed"] == "true", path
    robots = "SELECT count(*) FROM core.tenant_membership m JOIN core.app_user u ON u.id = m.user_id"
    assert value(db, f"{robots} WHERE m.tenant_id = %s AND u.kind = 'service'", tenant_a.id) == 1


async def test_a_key_reads_no_personal_data_of_its_owner(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    """کلید را برنامهٔ دیگری نگه می‌دارد؛ شماره و وضعیت عامل‌های ورود صاحبش به کار آن نمی‌آید."""
    allow_permissions({KEYS, READ})
    who = person(db, tenant_a, "صاحب کلید")
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        secret = (await make(await sign_in(app, tenant_a, who))).json()["api_key"]
        me = await ask(app, tenant_a, secret, "/me")
        assert me.status_code == 200, me.text
        assert (me.json()["display_name"], me.json()["session"]) == ("کاربر صاحب کلید", None)
        personal = ("phone", "email", "has_password", "totp_enabled", "recovery_codes")
        assert [me.json()[name] for name in personal] == [None] * len(personal)
        for path in ("/me/tenants", "/me/sessions", "/me/security-events"):
            assert (await ask(app, tenant_a, secret, path)).status_code == 403, path


@pytest.mark.parametrize("change", ["suspended", "removed"])
async def test_a_key_in_flight_does_not_outlive_its_author(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """کلید در راه است که مدیر دیگری صاحبش را کنار می‌گذارد. حذف باید کلید تازه را هم ببیند و باطل کند."""
    allow_permissions({KEYS, READ, "core.member.manage"})
    boss, author = person(db, tenant_a, owner=True), person(db, tenant_a)
    writing = asyncio.Event()

    async with signing_in(unlimited(app_settings), fake_sms) as app:
        admin, browser = await sign_in(app, tenant_a, boss), await sign_in(app, tenant_a, author)
        grantable = identity_keys._require_grantable

        async def slow(*args: Any) -> None:
            await grantable(*args)
            writing.set()
            await asyncio.sleep(0.4)

        monkeypatch.setattr(identity_keys, "_require_grantable", slow)

        async def stop() -> httpx.Response:
            await writing.wait()
            return await admin.patch(f"/core/members/{author.membership_id}", {"status": change}, version=1)

        made, stopped = await asyncio.gather(make(browser), stop())
        assert stopped.status_code == 200, stopped.text
        if made.status_code == 201:
            app.uncached()
            assert (await ask(app, tenant_a, made.json()["api_key"])).status_code in {401, 404}
    living = "SELECT count(*) FROM core.api_key WHERE user_id = %s AND revoked_at IS NULL"
    assert value(db, living, author.user_id) == (1 if change == "suspended" else 0)  # معلق شاید برگردد
