"""عامل دوم و شمارنده‌های حدس از راه HTTP: رمز به‌تنهایی درِ تازه‌ای نمی‌سازد، و غریبه صاحب حساب را بیرون نمی‌گذارد."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.identity import (
    PASSWORD,
    Browser,
    IdentityApp,
    Person,
    enrol,
    enter,
    events,
    execute,
    person,
    sign_in,
    signing_in,
    totp_secret,
    unlimited,
    value,
)
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant, fake_mobile

from hesabketab.core.domain.identity_secrets import PasswordHashes, totp_code
from hesabketab.core.infra.identity_runtime import Hasher, configure_identity
from hesabketab.core.infra.identity_sms import SmsOutbox
from hesabketab.kernel.security.local_keys import KekState, LocalKeyManager
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

NEW_PASSWORD = "Zagros-Balut 3308"
REFUSED = (401, "core.auth.invalid_credentials")
STEP_UP = (401, "core.auth.mfa_step_up_required")


@pytest.fixture
def keys(tmp_path: Path) -> LocalKeyManager:
    return LocalKeyManager(bytes(range(32)), KekState(tmp_path / "keks.json"))


def said(response: httpx.Response) -> tuple[int, str | None]:
    return response.status_code, response.json()["code"] if response.status_code >= 400 else None


async def by_code(app: IdentityApp, tenant: SeedTenant, who: Person) -> Browser:
    """ورود با کد پیامکی؛ پس رمز برای این نشست عامل دوم است."""
    browser = await app.browser(tenant.ref)
    asked = await browser.post("/auth/otp/request", {"purpose": "login", "phone": who.phone})
    body = {"challenge": asked.json()["challenge"], "code": await app.code_for(who.phone)}
    entered = await browser.post("/auth/otp/verify", body)
    assert (entered.status_code, entered.json()["status"]) == (200, "ok"), entered.text
    return browser


async def prove_password(browser: Browser, password: str) -> httpx.Response:
    return await browser.post("/auth/mfa/verify", {"method": "password", "code": password})


# ---------------------------------------------------------------- رمز به‌تنهایی


@pytest.mark.inv("INV-IAM-12")
async def test_the_password_alone_does_not_add_a_second_factor(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    fake_sms: FakeSms,
    keys: LocalKeyManager,
    allow_permissions: Callable[..., object],
) -> None:
    """کسی که فقط رمز مالک را دارد از کسب‌وکاری که عامل دوم نمی‌خواهد وارد می‌شود، ولی رمزساز خودش را ثبت نمی‌کند و درِ
    کسب‌وکار مالک را نمی‌گشاید."""
    allow_permissions({"core.member.read"})
    owner = person(db, tenant_a, owner=True)
    enter(db, tenant_b, owner.user_id)
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: keys) as app:
        thief = await app.browser(tenant_b.ref)
        assert (await thief.login(owner)).json()["status"] == "ok"
        assert said(await thief.post("/auth/totp", {"password": PASSWORD})) == STEP_UP
        moved = (await thief.post("/auth/switch-tenant", {"tenant_id": str(tenant_a.id)})).json()
        there = await app.browser(tenant_a.ref)
        claimed = await there.post("/auth/session-handoff", {"handoff_token": moved["handoff_token"]})
        assert claimed.json()["mfa_pending"] is True
        assert said(await there.post("/auth/totp", {"password": PASSWORD})) == STEP_UP
        assert said(await there.get("/core/members")) == (403, "core.auth.mfa_required")

        # نبودن فرستندهٔ پیامک در این فرایند، حساب را «بی عامل دوم» نمی‌کند
        configure_identity(replace(app.runtime, sms=SmsOutbox(None)))
        silent = await app.browser(tenant_a.ref)
        session = (await silent.login(owner)).json()["session"]
        assert (session["mfa_pending"], session["mfa_methods"]) == (True, [])
        assert said(await silent.post("/auth/totp", {"password": PASSWORD})) == STEP_UP
        configure_identity(app.runtime)
    assert fake_sms.sent == []
    assert value(db, "SELECT totp_secret_enc FROM core.user_credential WHERE user_id = %s", owner.user_id) is None


async def test_enrolling_and_confirming_both_need_a_fresh_second_factor(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, keys: LocalKeyManager
) -> None:
    who = person(db, tenant_a)
    age = "UPDATE core.user_session SET mfa_at = now() - %s WHERE user_id = %s"
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: keys) as app:
        browser = await sign_in(app, tenant_a, who)
        started = await browser.post("/auth/totp", {"password": PASSWORD})
        assert started.status_code == 200, started.text
        body = {"code": totp_code(totp_secret(started), int(time.time()) // 30)}
        execute(db, age, timedelta(minutes=16), who.user_id)
        assert said(await browser.post("/auth/totp/confirm", body)) == STEP_UP
        assert said(await browser.post("/auth/totp", {"password": PASSWORD})) == STEP_UP
        await app.step_up(browser, who)
        body = {"code": totp_code(totp_secret(started), int(time.time()) // 30)}
        assert (await browser.post("/auth/totp/confirm", body)).status_code == 200


# ---------------------------------------------------------------- غریبه‌ای که فقط شماره را دارد


@pytest.mark.inv("INV-IAM-14")
async def test_a_stranger_does_not_use_up_the_codes_of_the_second_factor(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    """سقف «یک کد در دقیقه» برای هر کسب‌وکار و هر کار جداست؛ کد عامل دوم را فقط کسی می‌شمارد که رمز را داده است."""
    owner = person(db, tenant_a, owner=True)
    enter(db, tenant_b, owner.user_id)
    async with signing_in(app_settings, fake_sms) as app:
        stranger = await app.browser(tenant_a.ref)
        asked = [
            await stranger.post("/auth/otp/request", {"purpose": purpose, "phone": owner.phone})
            for purpose in ("login", "login", "password_reset", "password_reset")
        ]
        assert [a.status_code for a in asked] == [202, 429, 202, 429]
        mine = await sign_in(app, tenant_a, owner)  # رمز و سپس کد پیامکی
        assert (await mine.get("/me")).json()["session"]["mfa_pending"] is False
        elsewhere = await app.browser(tenant_b.ref)
        there = await elsewhere.post("/auth/otp/request", {"purpose": "login", "phone": owner.phone})
        assert there.status_code == 202, there.text
        again = await mine.post("/auth/otp/request", {"purpose": "mfa"})
        assert said(again) == (429, "core.rate_limit.exceeded")  # خود او هم بیش از یک کد در دقیقه نمی‌گیرد
        await app.runtime.sms.drain()


@pytest.mark.inv("INV-IAM-12")
async def test_a_stranger_who_guesses_passwords_does_not_stop_the_owner(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    owner = person(db, tenant_a, owner=True)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        inside = await sign_in(app, tenant_a, owner)
        halfway = await app.browser(tenant_a.ref)
        ticket = (await halfway.login(owner)).json()["mfa_token"]
        stranger = await app.browser(tenant_a.ref)
        for _ in range(5):
            assert said(await stranger.login(owner, "guess")) == REFUSED
        assert said(await stranger.login(owner)) == REFUSED  # ورود با رمز قفل است، نه حساب

        await app.step_up(inside, owner)
        change = {"old_password": PASSWORD, "new_password": NEW_PASSWORD}
        assert said(await inside.post("/auth/password/change", change | {"old_password": "typo"})) == REFUSED
        asked = await halfway.post("/auth/otp/request", {"purpose": "mfa", "token": ticket})
        proof = {"mfa_token": ticket, "method": "otp_sms", "challenge": asked.json()["challenge"]}
        entered = await halfway.post("/auth/mfa/verify", proof | {"code": await app.code_for(owner.phone)})
        assert entered.status_code == 200, entered.text
        assert (await inside.post("/auth/password/change", change)).status_code == 200


@pytest.mark.inv("INV-IAM-14")
async def test_wrong_login_codes_do_not_close_the_codes_of_the_second_factor(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    owner = person(db, tenant_a, owner=True)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        stranger = await app.browser(tenant_a.ref)
        for _ in range(2):
            asked = await stranger.post("/auth/otp/request", {"purpose": "login", "phone": owner.phone})
            real = await app.code_for(owner.phone)
            wrong = {"challenge": asked.json()["challenge"], "code": f"{(int(real) + 1) % 10**6:06d}"}
            for _ in range(5):
                assert (await stranger.post("/auth/otp/verify", wrong)).status_code == 422
        await sign_in(app, tenant_a, owner)


# ---------------------------------------------------------------- شمارندهٔ عامل دوم


async def test_a_right_answer_ends_the_count_of_wrong_ones(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, keys: LocalKeyManager
) -> None:
    """شش اشتباه پراکنده در تأیید دوباره چیزی را قفل نمی‌کند، چون میان هر دو اشتباه پاسخ درست آمده است."""
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: keys) as app:
        mine = await enrol(app, tenant_a, person(db, tenant_a))
        for code in mine.recovery_codes[:6]:
            typo = {"method": "totp", "code": "000000"}
            assert said(await mine.browser.post("/auth/mfa/verify", typo)) == REFUSED
            right = await mine.browser.post("/auth/mfa/verify", {"method": "recovery", "code": code})
            assert right.status_code == 200, right.text
        assert (await (await app.browser(tenant_a.ref)).login(mine.who)).json()["status"] == "mfa_required"
    assert "account_locked" not in events(db, mine.who.user_id)


async def test_guesses_inside_a_session_lock_every_session_but_not_the_login(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """پنج حدس پیاپی، از هر نشست یا مسیری که باشد: پنجمی یک دقیقه قفل می‌کند و حدس بعدی دو برابر."""
    who = person(db, tenant_a)
    older = "UPDATE core.auth_event SET occurred_at = occurred_at - %s WHERE user_id = %s"
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        one, two = await by_code(app, tenant_a, who), await by_code(app, tenant_a, who)
        change = {"old_password": "guess", "new_password": NEW_PASSWORD}
        for browser in (one, two):
            assert said(await prove_password(browser, "guess")) == REFUSED
            assert said(await browser.post("/auth/password/change", change)) == REFUSED
        assert (await prove_password(two, PASSWORD)).status_code == 200  # چهار تا هنوز قفل نیست
        answers = await race(5, lambda n: (one, two)[n % 2].post("/auth/password/change", change))
        assert {getattr(a, "status_code", 0) for a in answers} == {401}
        assert said(await prove_password(one, PASSWORD)) == REFUSED
        assert said(await two.post("/auth/password/change", change | {"old_password": PASSWORD})) == REFUSED
        assert (await (await app.browser(tenant_a.ref)).login(who)).status_code == 200  # ورود شمارندهٔ خودش را دارد

        _age(db, older, timedelta(seconds=61), who)
        assert said(await prove_password(one, "guess")) == REFUSED  # ششمی: دو دقیقه
        _age(db, older, timedelta(seconds=61), who)
        assert said(await prove_password(one, PASSWORD)) == REFUSED
        _age(db, older, timedelta(seconds=61), who)
        assert (await prove_password(one, PASSWORD)).status_code == 200


def _age(db: Database, sql: str, by: timedelta, who: Person) -> None:
    with db.admin() as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute(sql, (by, who.user_id))


async def test_a_password_reset_does_not_buy_new_guesses_of_the_authenticator(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, keys: LocalKeyManager
) -> None:
    """دزد سیم‌کارت رمز را عوض می‌کند، ولی حدس‌های کد رمزساز از نو آغاز نمی‌شود."""
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: keys) as app:
        mine = await enrol(app, tenant_a, person(db, tenant_a))
        thief = await app.browser(tenant_a.ref)
        ticket = (await thief.login(mine.who)).json()["mfa_token"]
        for _ in range(5):
            guess = {"mfa_token": ticket, "method": "totp", "code": "000000"}
            assert said(await thief.post("/auth/mfa/verify", guess)) == REFUSED
        asked = await thief.post("/auth/otp/request", {"purpose": "password_reset", "phone": mine.who.phone})
        body = {"challenge": asked.json()["challenge"], "code": await app.code_for(mine.who.phone)}
        assert (await thief.post("/auth/password/reset", body | {"new_password": NEW_PASSWORD})).status_code == 204
        assert said(await thief.login(mine.who, NEW_PASSWORD)) == REFUSED


# ---------------------------------------------------------------- رمز تازه و بازنویسی hash


async def test_a_password_made_of_my_own_details_is_refused_on_every_path(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """شماره و رایانامهٔ خود کاربر، چه با بلیت رمز موقت و چه با کد پیامکی. رد شدن کد را نمی‌سوزاند، و پیش از کد درست هم
    گفته نمی‌شود؛ وگرنه غریبه رایانامهٔ حساب را از همین پاسخ می‌فهمید."""
    who = person(db, tenant_a)
    email = f"mahtab.{fake_mobile()[3:]}@example.test"
    execute(
        db,
        "INSERT INTO core.user_login_identifier (user_id, kind, value, verified_at) VALUES (%s, 'email', %s, now())",
        who.user_id,
        email,
    )
    personal = (422, "core.identity.credential_personal")
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        asked = await browser.post("/auth/otp/request", {"purpose": "password_reset", "phone": who.phone})
        code = await app.code_for(who.phone)
        body = {"challenge": asked.json()["challenge"], "code": code, "new_password": email}
        guess = body | {"code": f"{(int(code) + 1) % 10**6:06d}"}
        assert said(await browser.post("/auth/password/reset", guess)) == (422, "core.identity.otp_invalid")
        assert said(await browser.post("/auth/password/reset", body)) == personal
        body["new_password"] = NEW_PASSWORD
        assert (await browser.post("/auth/password/reset", body)).status_code == 204

        execute(db, "UPDATE core.user_credential SET must_change_password = true WHERE user_id = %s", who.user_id)
        ticket = (await browser.login(who, NEW_PASSWORD)).json()["mfa_token"]
        for own in (who.phone, email):
            tried = await browser.post("/auth/password/reset", {"mfa_token": ticket, "new_password": own})
            assert said(tried) == personal
        done = await browser.post("/auth/password/reset", {"mfa_token": ticket, "new_password": PASSWORD})
        assert done.status_code == 204, done.text


async def test_one_character_is_never_a_password(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """«ﷺ» با NFKC هجده حرف می‌شود؛ طول، کوتاه‌ترِ متن نوشته‌شده و متن یکدست است."""
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who, strong=False)
        body = {"old_password": PASSWORD, "new_password": "\ufdfa"}
        assert said(await browser.post("/auth/password/change", body)) == (422, "core.identity.credential_too_short")


async def test_two_logins_that_both_renew_an_old_hash_both_succeed(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """بازنویسی hash با عددهای تازه تغییر رمز نیست؛ ورود هم‌زمان دیگر دوباره می‌سنجد و رد نمی‌شود."""
    who = person(db, tenant_a)
    weaker = PasswordHashes(memory_kib=8 * 1024, time_cost=1)
    execute(
        db,
        "UPDATE core.user_credential SET password_hash = %s WHERE user_id = %s",
        weaker.hash(PASSWORD),
        who.user_id,
    )
    async with signing_in(unlimited(app_settings), fake_sms, hasher=Hasher(threads=4)) as app:
        browsers = [await app.browser(tenant_a.ref) for _ in range(4)]
        answers = await race(4, lambda n: browsers[n].login(who))
        assert [getattr(a, "status_code", 0) for a in answers] == [200] * 4
    stored = value(db, "SELECT password_hash FROM core.user_credential WHERE user_id = %s", who.user_id)
    assert not PasswordHashes().needs_rehash(stored)
    assert value(db, "SELECT failed_count FROM core.user_credential WHERE user_id = %s", who.user_id) == 0


# ---------------------------------------------------------------- نشست در راه یک کسب‌وکار دیگر


async def test_a_pending_handoff_is_not_a_session_and_ends_with_its_source(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    enter(db, tenant_b, who.user_id)
    target = {"tenant_id": str(tenant_b.id)}
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        here, spare = await sign_in(app, tenant_a, who), await sign_in(app, tenant_a, who)
        kept = (await spare.post("/auth/switch-tenant", target)).json()["handoff_token"]
        for ending in ("logout", "list"):
            source = await sign_in(app, tenant_a, who)
            token = (await source.post("/auth/switch-tenant", target)).json()["handoff_token"]
            mine = (await here.get("/me/sessions")).json()["data"]
            assert len(mine) == 3  # دو نشست در راه دیده نمی‌شوند
            if ending == "logout":
                assert (await source.post("/auth/logout")).status_code == 204
            else:
                source_id = (await source.get("/me")).json()["session"]["id"]
                assert (await here.call("DELETE", f"/me/sessions/{source_id}")).status_code == 204
            there = await app.browser(tenant_b.ref)
            assert said(await there.post("/auth/session-handoff", {"handoff_token": token})) == REFUSED, ending
        there = await app.browser(tenant_b.ref)
        assert (await there.post("/auth/session-handoff", {"handoff_token": kept})).status_code == 200
        assert len((await here.get("/me/sessions")).json()["data"]) == 3
