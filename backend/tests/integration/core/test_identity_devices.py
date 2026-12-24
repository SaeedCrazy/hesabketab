"""دستگاه، توکن دستگاه و PIN صندوق از راه HTTP (INV-IAM-06، INV-IAM-09)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.identity import (
    NativeApp,
    enter,
    events,
    execute,
    person,
    sign_in,
    signing_in,
    unlimited,
    value,
)
from tests.support.identity_devices import (
    CASHIER,
    PIN,
    DeviceKey,
    b64,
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

from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.security.local_keys import KekState, LocalKeyManager
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

type Allow = Callable[..., object]

# ---------------------------------------------------------------- ثبت دستگاه


@pytest.mark.parametrize("alg", ["ed25519", "ecdsa_p256"])
@pytest.mark.inv("INV-IAM-09")
async def test_inv_iam_09_a_device_enrols_once_and_signs_in_with_its_key(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow, alg: str
) -> None:
    allow_permissions(CASHIER)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a), strong=False)
        created = await register(browser, tenant_a)
        assert created.status_code == 201, created.text
        body = created.json()
        code, device_id = body["enrollment_code"], body["id"]
        assert body["status"] == "pending"
        stored = value(db, "SELECT d::text FROM core.device d WHERE id = %s", device_id)
        assert code.replace("-", "") not in stored.replace("-", "")
        key, client = DeviceKey(alg), await app.native(tenant_a.ref, "pos")
        assert (await token_for(client, device_id, key)).status_code == 401  # هنوز فعال نیست
        path = f"/core/devices/{device_id}/enroll"
        typed = code.lower().replace("-", " ")  # همان‌طور که کسی با دست وارد می‌کند
        enrolled = await client.post(path, enrolment(typed, key))
        assert enrolled.status_code == 200, enrolled.text
        assert enrolled.json()["status"] == "active"
        repeated = await client.post(path, enrolment(code, DeviceKey(alg)))
        assert (repeated.status_code, repeated.json()["code"]) == (409, "core.device.enrollment_expired")
        issued = await token_for(client, device_id, key)
        assert issued.status_code == 200, issued.text
        token = issued.json()["device_token"]
        life = datetime.fromisoformat(issued.json()["expires_at"]) - value(db, "SELECT now()")
        assert timedelta(minutes=59) < life <= timedelta(hours=1)
        held = value(db, "SELECT token_hash FROM core.device_token WHERE device_id = %s", device_id)
        assert held == hashlib.sha256(token.encode()).digest()
        if alg == "ecdsa_p256":  # امضای DER هم پذیرفته است
            challenge = (await client.post("/auth/device/challenge", {"device_id": device_id})).json()["challenge"]
            der = {"challenge": challenge, "signature": key.sign(challenge, webcrypto=False)}
            assert (await client.post("/auth/device/token", der)).status_code == 200


@pytest.mark.inv("INV-IAM-09")
async def test_inv_iam_09_two_devices_race_for_one_code(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions(CASHIER)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a), strong=False)
        created = (await register(browser, tenant_a)).json()
        keys = [DeviceKey() for _ in range(5)]
        clients = [await app.native(tenant_a.ref, "pos") for _ in keys]
        path = f"/core/devices/{created['id']}/enroll"
        answers = await race(5, lambda n: clients[n].post(path, enrolment(created["enrollment_code"], keys[n])))
        statuses = [getattr(a, "status_code", 0) for a in answers]
        assert sorted(statuses) == [200, 409, 409, 409, 409]
        winner = statuses.index(200)
        signed = [(await token_for(clients[n], created["id"], keys[n])).status_code for n in range(5)]
        assert signed == [200 if n == winner else 401 for n in range(5)]


@pytest.mark.inv("INV-IAM-09")
async def test_inv_iam_09_every_bad_enrolment_gets_one_answer(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    allow_permissions(CASHIER)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a), strong=False)
        fresh, old = (await register(browser, tenant_a)).json(), (await register(browser, tenant_a)).json()
        with db.admin() as conn:
            conn.execute("SET session_replication_role = replica")
            conn.execute("UPDATE core.device SET enrollment_expires_at = now() WHERE id = %s", (old["id"],))
        here, there = await app.native(tenant_a.ref, "pos"), await app.native(tenant_b.ref, "pos")
        key = DeviceKey()
        tries = {
            "wrong": (here, fresh["id"], "AAAA-AAAA-AAAA-AAAA"),
            "of another device": (here, fresh["id"], old["enrollment_code"]),
            "expired": (here, old["id"], old["enrollment_code"]),
            "unknown": (here, str(uuid4()), fresh["enrollment_code"]),
            "other workspace": (there, fresh["id"], fresh["enrollment_code"]),
        }
        answers = {}
        for name, (client, device_id, code) in tries.items():
            response = await client.post(f"/core/devices/{device_id}/enroll", enrolment(code, key))
            answers[name] = (response.status_code, response.json()["code"], response.json()["params"])
        assert set(map(repr, answers.values())) == {repr((409, "core.device.enrollment_expired", {}))}, answers
        for broken in ("", "!!", b64(bytes(31)), b64(b"\x04" + bytes(64))):
            for alg in ("ed25519", "ecdsa_p256"):
                body = {**enrolment(fresh["enrollment_code"], key), "key_alg": alg, "public_key": broken}
                response = await here.post(f"/core/devices/{fresh['id']}/enroll", body)
                assert response.json()["code"] == "core.device.key_invalid", (alg, broken)


@pytest.mark.inv("INV-IAM-05")
async def test_inv_iam_05_a_device_challenge_works_once_for_one_minute(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
    frozen_clock: Any,
) -> None:
    allow_permissions(CASHIER)
    async with signing_in(unlimited(app_settings), fake_sms, clock=frozen_clock) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a), strong=False)
        till = await working_till(app, browser, tenant_a)

        async def challenge() -> str:
            asked = await till.client.post("/auth/device/challenge", {"device_id": till.id})
            assert asked.json()["expires_in"] == 60
            return str(asked.json()["challenge"])

        async def answer(text: str, signature: str, client: NativeApp = till.client) -> int:
            return (await client.post("/auth/device/token", {"challenge": text, "signature": signature})).status_code

        first = await challenge()
        answers = await race(4, lambda _: answer(first, till.key.sign(first)))
        assert sorted(answers, key=str) == [200, 401, 401, 401]  # ضبط پاسخ دستگاه توکن دوم نمی‌سازد
        second = await challenge()
        assert await answer(second, DeviceKey().sign(second)) == 401
        assert await answer(second, till.key.sign(second, prefix="")) == 401  # امضای بی پیشوند ورود
        assert await answer(second, till.key.sign(first)) == 401
        assert await answer(second, "!!") == 401
        assert await answer(second, till.key.sign(second), await app.native(tenant_b.ref, "pos")) == 401
        frozen_clock.advance(timedelta(seconds=60))
        assert await answer(second, till.key.sign(second)) == 401
        frozen_clock.advance(-timedelta(milliseconds=1))
        assert await answer(second, till.key.sign(second)) == 200
        unknown = await till.client.post("/auth/device/challenge", {"device_id": str(uuid4())})
        assert (unknown.status_code, set(unknown.json())) == (200, {"challenge", "expires_in"})


# ---------------------------------------------------------------- PIN


@pytest.mark.inv("INV-IAM-06")
async def test_inv_iam_06_a_pin_works_only_on_a_registered_device(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    allow_permissions(CASHIER)
    cashier, elsewhere = person(db, tenant_a), person(db, tenant_b)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, cashier, strong=False)
        assert (await set_pin(browser, cashier)).status_code == 204
        there = await sign_in(app, tenant_b, elsewhere, strong=False)
        assert (await set_pin(there, elsewhere)).status_code == 204
        till = await working_till(app, browser, tenant_a)
        body = {"membership_id": str(cashier.membership_id), "pin": PIN}
        assert (await browser.post("/auth/pin-login", body)).status_code == 401  # نشست مرورگر دستگاه نیست
        nobody = await app.native(tenant_a.ref, "pos")
        assert (await nobody.post("/auth/pin-login", body)).status_code == 401
        assert (await pin_login(till, elsewhere.membership_id)).status_code == 401  # عضو کسب‌وکار دیگر
        assert (await pin_login(till, uuid4())).status_code == 401
        opened = await pin_login(till, cashier.membership_id, "۴۸۲۶")
        seated = seat(app, till, opened)
        assert (await seated.get("/core/members")).status_code == 200
        row = "SELECT client_kind || ' ' || array_to_string(amr, '+') FROM core.user_session WHERE id = %s"
        assert value(db, row, opened.json()["id"]) == "pos device_key+pin"
        life = "SELECT absolute_expires_at - created_at FROM core.user_session WHERE id = %s"
        assert value(db, life, opened.json()["id"]) <= timedelta(hours=12)
        # توکن خود دستگاه کاربر نیست و توکن نشست PIN بیرون از همان کسب‌وکار کار نمی‌کند
        assert (await till.client.get("/me")).status_code == 403
        foreign = await app.native(tenant_b.ref, "pos")
        foreign.token = seated.token
        assert (await foreign.get("/core/members")).status_code == 404
        carried = await app.native(tenant_b.ref, "pos")
        carried.token = till.client.token
        assert (await carried.post("/auth/pin-login", body)).status_code == 404


@pytest.mark.inv("INV-IAM-06")
async def test_inv_iam_06_a_pin_session_cannot_change_the_account(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
    tmp_path: Path,
) -> None:
    """صندوق بازمانده: رهگذر نه رمز و PIN را عوض می‌کند، نه عامل دوم می‌گیرد و نه نشست‌های دیگر صاحبش را می‌بندد."""
    allow_permissions({*CASHIER, "core.member.manage"})
    cashier, colleague = person(db, tenant_a), person(db, tenant_a)
    totp_keys = LocalKeyManager(bytes(range(32)), KekState(tmp_path / "keks.json"))
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: totp_keys) as app:
        browser = await sign_in(app, tenant_a, cashier, strong=False)
        await set_pin(browser, cashier)
        till = await working_till(app, browser, tenant_a)
        seated = seat(app, till, await pin_login(till, cashier.membership_id))
        mine = (await browser.get("/me")).json()["session"]["id"]
        new_password = {"old_password": cashier.password, "new_password": "Zagros-Balut 3308"}
        attempts = [
            await seated.call("PUT", f"/core/members/{cashier.membership_id}/pin", {"pin": "5937"}),
            await seated.call("PUT", f"/core/members/{colleague.membership_id}/pin", {"pin": "5937"}),
            await seated.post("/auth/password/change", new_password),
            await seated.post("/auth/totp", {"password": cashier.password}),
            await seated.post("/auth/logout-all"),
            await seated.call("DELETE", f"/me/sessions/{mine}"),
        ]
        assert {a.status_code for a in attempts} <= {401, 403}, [(str(a.request.url), a.text) for a in attempts]
        assert (await browser.get("/me")).status_code == 200
        assert (await seated.post("/auth/logout")).status_code == 204
        assert (await seated.get("/core/members")).status_code == 401


@pytest.mark.inv("INV-IAM-06")
async def test_inv_iam_06_guessing_a_pin_locks_it_twice_and_then_for_good(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions(CASHIER)
    cashier = person(db, tenant_a)
    state = "SELECT failed_count FROM core.member_pin WHERE membership_id = %s"
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, cashier, strong=False)
        await set_pin(browser, cashier)
        till = await working_till(app, browser, tenant_a)

        async def guess(times: int) -> None:
            answers = await race(times, lambda _: pin_login(till, cashier.membership_id, "9173"))
            assert {getattr(a, "status_code", 0) for a in answers} == {401}

        await guess(8)  # حدس‌های هم‌زمان: پس از پنجمی قفل است و بقیه شمرده نمی‌شوند
        assert value(db, state, cashier.membership_id) == 5
        assert (await pin_login(till, cashier.membership_id)).status_code == 401
        execute(db, "UPDATE core.member_pin SET locked_until = now() WHERE membership_id = %s", cashier.membership_id)
        await guess(5)
        assert value(db, state, cashier.membership_id) == 10
        execute(db, "UPDATE core.member_pin SET locked_until = now() WHERE membership_id = %s", cashier.membership_id)
        assert (await pin_login(till, cashier.membership_id)).status_code == 401  # گذشت زمان دیگر بازش نمی‌کند
        assert (await (await app.browser(tenant_a.ref)).login(cashier)).status_code == 200  # قفل رمز جداست
        assert (await pin_login(till, cashier.membership_id)).status_code == 200
        assert value(db, state, cashier.membership_id) == 0
    assert events(db, cashier.user_id).count("pin_failed") == 15


async def test_who_may_set_a_pin(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions({*CASHIER, "core.member.manage"})
    boss, manager, cashier = person(db, tenant_a, owner=True), person(db, tenant_a), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        weak = await sign_in(app, tenant_a, manager, strong=False)
        assert (await set_pin(weak, cashier)).json()["code"] == "core.auth.mfa_step_up_required"
        browser = await sign_in(app, tenant_a, manager)
        assert (await set_pin(browser, cashier)).status_code == 204
        owner_pin = await set_pin(browser, boss)
        assert (owner_pin.status_code, owner_pin.json()["code"]) == (403, "core.member.owner_protected")
        for bad in ("123", "123456789", "abcd", "1111", "1234", "4321", "٠٠٠٠"):
            refused = await set_pin(browser, manager, bad)
            assert refused.status_code == 422, bad
            assert bad not in refused.text
        allow_permissions(CASHIER)
        assert (await set_pin(browser, cashier)).json()["code"] == "core.auth.forbidden"
        assert (await set_pin(browser, manager, "۵۹۳۷")).status_code == 204
        execute(db, "UPDATE core.tenant_membership SET status = 'suspended' WHERE id = %s", cashier.membership_id)
        allow_permissions({*CASHIER, "core.member.manage"})
        assert (await set_pin(browser, cashier)).json()["code"] == "core.state.invalid_transition"
    stored = value(db, "SELECT pin_hash FROM core.member_pin WHERE membership_id = %s", manager.membership_id)
    assert stored.startswith("$argon2id$")


# ---------------------------------------------------------------- پایان دستگاه


@pytest.mark.parametrize("status", ["lost", "revoked"])
@pytest.mark.inv("INV-IAM-06")
@pytest.mark.inv("INV-IAM-16")
async def test_inv_iam_06_a_lost_device_takes_its_sessions_with_it(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
    status: str,
) -> None:
    allow_permissions(CASHIER)
    cashier = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, cashier, strong=False)
        await set_pin(browser, cashier)
        till, other = await working_till(app, browser, tenant_a), await working_till(app, browser, tenant_a)
        seated = seat(app, till, await pin_login(till, cashier.membership_id))
        beside = seat(app, other, await pin_login(other, cashier.membership_id))
        assert (await seated.get("/core/members")).status_code == 200
        body = {"status": status, "reason": "در تاکسی جا ماند"}
        closed = await browser.post(f"/core/devices/{till.id}/revoke", body)
        assert (closed.status_code, closed.json()["status"]) == (200, status), closed.text
        assert (await seated.get("/core/members")).status_code == 401  # همان لحظه، با وجود کش
        assert (await pin_login(till, cashier.membership_id)).status_code == 401
        assert (await token_for(till.client, till.id, till.key)).status_code == 401
        assert (await beside.get("/core/members")).status_code == 200
        assert (await browser.get("/core/members")).status_code == 200
        again = await browser.post(f"/core/devices/{till.id}/revoke", body)
        assert (again.status_code, again.json()["code"]) == (409, "core.state.invalid_transition")
    recorded = "SELECT count(*) FROM core.outbox_event WHERE aggregate_id = %s AND event_type = 'core.device.revoked'"
    assert value(db, recorded, UUID(till.id)) == 1


@pytest.mark.inv("INV-IAM-09")
async def test_inv_iam_09_a_pending_device_can_be_cancelled(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions(CASHIER)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a), strong=False)
        created = (await register(browser, tenant_a)).json()
        path = f"/core/devices/{created['id']}/revoke"
        lost = await browser.post(path, {"status": "lost", "reason": "x"})  # هنوز به کسی داده نشده که گم شود
        assert lost.json()["code"] == "core.state.invalid_transition"
        assert (await browser.post(path, {"reason": "اشتباه ثبت شد"})).status_code == 200
        client = await app.native(tenant_a.ref, "pos")
        late = await client.post(
            f"/core/devices/{created['id']}/enroll", enrolment(created["enrollment_code"], DeviceKey())
        )
        assert late.status_code == 409


# ---------------------------------------------------------------- دامنه، مجوز و تکرار


async def test_devices_stay_inside_the_branches_of_the_manager(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    other_branch = uuid7()
    execute(
        db,
        "INSERT INTO core.branch (id, tenant_id, company_id, code, name) VALUES (%s, %s, %s, 'second', 'شعبهٔ دوم')",
        other_branch,
        tenant_a.id,
        tenant_a.company_id,
    )
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        allow_permissions(CASHIER)
        browser = await sign_in(app, tenant_a, person(db, tenant_a), strong=False)
        mine = (await register(browser, tenant_a)).json()["id"]
        hidden = (await register(browser, tenant_a, branch_id=str(other_branch))).json()["id"]
        strangers = await sign_in(app, tenant_b, person(db, tenant_b), strong=False)
        foreign = (await register(strangers, tenant_b)).json()["id"]
        everything = {d["id"] for d in (await browser.get("/core/devices")).json()["data"]}
        assert everything == {mine, hidden}

        allow_permissions(CASHIER, scopes={"branch_id": {tenant_a.branch_id}})
        listed = (await browser.get("/core/devices")).json()["data"]
        assert [d["id"] for d in listed] == [mine]
        assert "enrollment_code" not in listed[0]
        assert (await register(browser, tenant_a, branch_id=str(other_branch))).status_code == 403
        reason = {"reason": "آزمون"}
        assert (await browser.post(f"/core/devices/{hidden}/revoke", reason)).status_code == 403
        for unknown in (foreign, str(uuid4())):
            missing = await browser.post(f"/core/devices/{unknown}/revoke", reason)
            assert (missing.status_code, missing.json()["code"]) == (404, "core.resource.not_found")
        allow_permissions(CASHIER)
        wrong = await register(browser, tenant_a, company_id=str(tenant_b.company_id))
        assert wrong.status_code in {404, 409, 422}, wrong.text


async def test_every_device_route_needs_its_permission(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions({"core.member.read"})
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a), strong=False)
        answers = [
            await browser.get("/core/devices"),
            await register(browser, tenant_a),
            await browser.post(f"/core/devices/{uuid4()}/revoke", {"reason": "x"}),
        ]
    assert [(a.status_code, a.json()["code"]) for a in answers] == [(403, "core.auth.forbidden")] * 3


@pytest.mark.inv("INV-IDEM-03")
async def test_inv_idem_03_a_repeated_registration_does_not_show_the_code_again(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    allow_permissions(CASHIER)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, person(db, tenant_a), strong=False)
        body = {"company_id": str(tenant_a.company_id), "kind": "windows", "name": "رایانهٔ دفتر"}
        headers = {"Idempotency-Key": str(uuid4())}
        first = await browser.post("/core/devices", body, headers=headers)
        second = await browser.post("/core/devices", body, headers=headers)
        code = first.json().pop("enrollment_code")
        assert code
        assert second.status_code == 201
        assert second.json()["id"] == first.json()["id"]
        assert second.json().get("enrollment_code") is None
        assert (await browser.post("/core/devices", body)).status_code == 428  # بی کلید پذیرفته نیست
        pos = {**body, "kind": "pos"}
        no_branch = await browser.post("/core/devices", pos, headers={"Idempotency-Key": str(uuid4())})
        assert [e["pointer"] for e in no_branch.json()["errors"]] == ["/branch_id"]
    kept = value(db, "SELECT count(*) FROM core.idempotency_key i WHERE strpos(i::text, %s) > 0", code)
    assert kept == 0


async def test_a_device_of_a_member_in_two_workspaces_opens_only_its_own(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Allow,
) -> None:
    allow_permissions(CASHIER)
    both = person(db, tenant_a)
    enter(db, tenant_b, both.user_id)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, both, strong=False)
        await set_pin(browser, both)
        till = await working_till(app, browser, tenant_a)
        seated = seat(app, till, await pin_login(till, both.membership_id))
        moved = await seated.post("/auth/switch-tenant", {"tenant_id": str(tenant_b.id)})
        assert moved.status_code in {401, 403}, moved.text
