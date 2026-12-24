"""نشست: کوکی، CSRF، چرخش، خروج، تحویل میان دو میزبان و کش (INV-IAM-05، INV-IAM-16، INV-SEC-05)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.identity import (
    Browser,
    IdentityApp,
    Person,
    enter,
    events,
    execute,
    person,
    signing_in,
    unlimited,
    value,
)
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant

from hesabketab.core.api.identity_sessions import SessionResolver, require_recent_mfa
from hesabketab.core.infra.identity_cache import CACHE_TTL_S, CredentialCache
from hesabketab.kernel.context import ClientInfo, Principal, RequestContext
from hesabketab.kernel.http.credentials import PresentedCredential
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

CLIENT = ClientInfo("web", "2027.1.0")
SESSION, CSRF = "__Host-hk_session", "__Host-hk_csrf"


async def signed_in(app: IdentityApp, tenant: SeedTenant, who: Person) -> Browser:
    browser = await app.browser(tenant.ref)
    response = await browser.login(who)
    assert response.json()["status"] == "ok", response.text
    return browser


def copy_of(browser: Browser) -> Browser:
    """همان کوکی‌ها در دست کس دیگر."""
    stolen = Browser(browser.http, browser.host)
    stolen.cookies = dict(browser.cookies)
    return stolen


async def alive(browser: Browser) -> bool:
    status = (await browser.get("/me")).status_code
    assert status in {200, 401}
    return status == 200


# ---------------------------------------------------------------- کوکی و CSRF


@pytest.mark.inv("INV-SEC-05")
async def test_cookie_flags(app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms) -> None:
    async with signing_in(app_settings, fake_sms) as app:
        browser = await signed_in(app, tenant_a, person(db, tenant_a))
        session, csrf = browser.attributes[SESSION], browser.attributes[CSRF]
        for cookie in (session, csrf):
            assert cookie["secure"]
            assert cookie["samesite"] == "lax"
            assert cookie["path"] == "/"
            assert not cookie["domain"]
        assert session["httponly"]
        assert not csrf["httponly"]  # برنامهٔ وب باید آن را در سرآیند برگرداند
        assert 0 < int(session["max-age"]) <= 43_200
        assert browser.cookies[SESSION] != browser.cookies[CSRF]
        assert (await browser.post("/auth/logout")).status_code == 204
        assert browser.cookies == {}


@pytest.mark.inv("INV-SEC-05")
async def test_csrf_required_on_unsafe_methods(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await signed_in(app, tenant_a, person(db, tenant_a))
        for path in ("/auth/logout", "/auth/logout-all", "/auth/recovery-codes"):
            missing = await browser.post(path, csrf=False)
            wrong = await browser.post(path, csrf=False, headers={"X-HK-CSRF": "x" * 32})
            assert [r.json()["code"] for r in (missing, wrong)] == ["core.auth.csrf_failed"] * 2, path
        assert (await browser.call("PATCH", "/me", {"locale": "en-US"}, csrf=False)).status_code == 403
        assert await alive(browser)
        assert (await browser.post("/auth/logout")).status_code == 204


@pytest.mark.inv("INV-SEC-05")
async def test_a_script_cannot_get_the_browser_token_by_naming_a_native_app(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(app_settings, fake_sms) as app:
        browser = await signed_in(app, tenant_a, who)
        response = await browser.post(
            "/auth/switch-tenant", {"tenant_id": str(tenant_a.id)}, headers={"X-HK-Client": "windows/2027.1.0"}
        )
        assert response.status_code == 200, response.text
        assert response.json()["session"]["access_token"] is None
        assert (browser.token or "") not in response.text
        app_client = await app.native(tenant_a.ref)
        native = await app_client.login(who)
        assert native.json()["session"]["access_token"] == app_client.token
        assert "set-cookie" not in native.headers
        assert (await app_client.get("/me")).status_code == 200


# ---------------------------------------------------------------- توکن و چرخش


@pytest.mark.inv("INV-IAM-05")
async def test_inv_iam_05_only_the_hash_of_a_token_is_stored(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(app_settings, fake_sms) as app:
        browser = await signed_in(app, tenant_a, who)
        token = browser.token or ""
    assert re.fullmatch(r"hks\.[A-Za-z0-9_-]{43}", token)
    stored = value(db, "SELECT token_hash FROM core.user_session WHERE user_id = %s", who.user_id)
    assert stored == hashlib.sha256(token.encode()).digest()
    row = value(db, "SELECT s::text FROM core.user_session s WHERE user_id = %s", who.user_id)
    assert token[4:] not in row


@pytest.mark.inv("INV-IAM-05")
async def test_inv_iam_05_a_stolen_token_dies_with_the_rotation(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await signed_in(app, tenant_a, who)
        thief = copy_of(browser)
        assert await alive(thief)
        stepped = await browser.post("/auth/otp/request", {"purpose": "mfa"})
        body = {
            "method": "otp_sms",
            "challenge": stepped.json()["challenge"],
            "code": await app.code_for(who.phone),
        }
        assert (await browser.post("/auth/mfa/verify", body)).status_code == 200
        assert browser.token != thief.token
        assert await alive(browser)
        assert not await alive(thief)
        assert (await browser.get("/me")).json()["session"]["mfa_at"] is not None


@pytest.mark.inv("INV-IAM-05")
async def test_inv_iam_05_two_rotations_of_one_token_leave_one_winner(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """دزد و صاحب توکن هم‌زمان آن را می‌چرخانند: فقط یکی توکن زنده دارد و دیگری بیرون است."""
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        original = await signed_in(app, tenant_a, who)
        rivals = [copy_of(original) for _ in range(5)]
        body = {"tenant_id": str(tenant_a.id)}
        answers = await race(5, lambda n: rivals[n].post("/auth/switch-tenant", body))
        statuses = [getattr(a, "status_code", 0) for a in answers]
        assert sorted(statuses) == [200, 401, 401, 401, 401]
        assert [await alive(r) for r in rivals] == [s == 200 for s in statuses]
        assert not await alive(original)


async def test_a_planted_cookie_never_becomes_the_session(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """تثبیت نشست: توکنی که مهاجم پیش از ورود در مرورگر گذاشته، پس از ورود هم هیچ ارزشی ندارد."""
    victim, attacker = person(db, tenant_a), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        invented = await app.browser(tenant_a.ref)
        invented.cookies = {SESSION: "hks." + "A" * 43, CSRF: "planted"}
        assert (await invented.login(victim)).status_code == 200
        assert invented.token != "hks." + "A" * 43
        planted = await signed_in(app, tenant_a, attacker)
        mallory = copy_of(planted)
        assert (await planted.login(victim)).status_code == 200  # مرورگر قربانی با نشست مهاجم
        assert (await planted.get("/me")).json()["id"] == str(victim.user_id)
        assert not await alive(mallory)  # نشست پیشین همان مرورگر بسته شد
        assert planted.token != mallory.token


# ---------------------------------------------------------------- پایان نشست


async def test_logout_ends_this_session_and_logout_all_ends_every_one(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    enter(db, tenant_b, who.user_id)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        one, two = await signed_in(app, tenant_a, who), await signed_in(app, tenant_b, who)
        gone = copy_of(one)
        assert (await one.post("/auth/logout")).status_code == 204
        assert not await alive(gone)
        assert await alive(two)
        three = await signed_in(app, tenant_a, who)
        listed = (await three.get("/me/sessions")).json()["data"]
        assert [s["current"] for s in listed].count(True) == 1
        assert len(listed) == 2
        copies = [copy_of(two), copy_of(three)]
        assert (await three.post("/auth/logout-all")).status_code == 204
        assert [await alive(c) for c in copies] == [False, False]
    assert events(db, who.user_id)[-1] == "all_sessions_revoked"


@pytest.mark.inv("INV-IAM-16")
async def test_inv_iam_16_logout_everywhere_wins_over_a_login_in_flight(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """بلیت عامل دوم که پیش از «خروج از همه‌جا» صادر شده است پس از آن نشست نمی‌سازد."""
    owner = person(db, tenant_a, owner=True)
    async with signing_in(unlimited(app_settings), fake_sms) as app:

        async def begin(browser: Browser) -> dict[str, str]:
            ticket = (await browser.login(owner)).json()["mfa_token"]
            asked = await browser.post("/auth/otp/request", {"purpose": "mfa", "token": ticket})
            return {
                "mfa_token": ticket,
                "method": "otp_sms",
                "challenge": asked.json()["challenge"],
                "code": await app.code_for(owner.phone),
            }

        here, there = await app.browser(tenant_a.ref), await app.browser(tenant_a.ref)
        assert (await here.post("/auth/mfa/verify", await begin(here))).status_code == 200
        pending = await begin(there)
        assert (await here.post("/auth/logout-all")).status_code == 204
        assert (await there.post("/auth/mfa/verify", pending)).status_code == 401


async def test_one_of_my_sessions_can_be_ended(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who, stranger = person(db, tenant_a), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        here, lost = await signed_in(app, tenant_a, who), await signed_in(app, tenant_a, who)
        other = await signed_in(app, tenant_a, stranger)
        lost_id = (await lost.get("/me")).json()["session"]["id"]
        not_mine = await other.call("DELETE", f"/me/sessions/{lost_id}")
        assert (not_mine.status_code, not_mine.json()["code"]) == (404, "core.resource.not_found")
        assert await alive(lost)
        assert (await here.call("DELETE", f"/me/sessions/{lost_id}")).status_code == 204
        assert not await alive(lost)
        assert (await here.call("DELETE", f"/me/sessions/{lost_id}")).status_code == 404
        seen = {e["event"] for e in (await here.get("/me/security-events")).json()["data"]}
        assert {"login_succeeded", "session_revoked"} <= seen


@pytest.mark.parametrize("cause", ["idle", "absolute", "user", "membership", "epoch"])
@pytest.mark.inv("INV-IAM-16")
async def test_inv_iam_16_a_session_dies_with_its_cause(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, cause: str
) -> None:
    who = person(db, tenant_a)
    changes = {
        "idle": "UPDATE core.user_session SET last_seen_at = now() - interval '1801 seconds' WHERE user_id = %s",
        "absolute": "UPDATE core.user_session SET absolute_expires_at = now() WHERE user_id = %s",
        "user": "UPDATE core.app_user SET status = 'disabled' WHERE id = %s",
        "membership": "UPDATE core.tenant_membership SET status = 'suspended' WHERE user_id = %s",
        "epoch": "UPDATE core.app_user SET security_epoch = security_epoch + 1 WHERE id = %s",
    }
    async with signing_in(app_settings, fake_sms) as app:
        browser = await signed_in(app, tenant_a, who)
        app.uncached()
        assert await alive(browser)
        with db.admin() as conn:
            conn.execute("SET session_replication_role = replica")
            conn.execute(changes[cause].encode(), (who.user_id,))
        app.uncached()
        response = await browser.get("/me")
        if cause == "membership":  # خود کاربر هنوز هست، ولی کسب‌وکار برایش بسته است
            assert (response.status_code, response.json()["tenant"]) == (200, None)
        else:
            assert response.status_code == 401


# ---------------------------------------------------------------- کش


async def test_a_change_in_another_process_is_seen_within_30_seconds(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    fake_sms: FakeSms,
) -> None:
    clock = [1000.0]
    resolver = SessionResolver(CredentialCache(clock=lambda: clock[0]))
    who = person(db, tenant_a)
    async with signing_in(app_settings, fake_sms) as app:
        browser = await signed_in(app, tenant_a, who)
        shown = PresentedCredential(
            kind="cookie", secret=browser.token or "", ip=None, user_agent=None, tenant=tenant_a.ref
        )
        assert (await resolver.resolve(shown, CLIENT)) is not None
        execute(
            db,
            "UPDATE core.user_session SET revoked_at = now(), revoke_reason = 'test' WHERE user_id = %s",
            who.user_id,
        )
        clock[0] += CACHE_TTL_S - 0.001
        assert (await resolver.resolve(shown, CLIENT)) is not None
        clock[0] += 0.001
        assert (await resolver.resolve(shown, CLIENT)) is None


@pytest.mark.inv("INV-IAM-16")
async def test_inv_iam_16_a_critical_route_does_not_trust_the_cache(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    fake_sms: FakeSms,
    allow_permissions: Callable[..., object],
) -> None:
    """مدیر معلق‌شده در فرایند دیگر تا ۳۰ ثانیه در کش این فرایند هست، ولی کار بحرانی همان لحظه رد می‌شود."""
    allow_permissions({"core.member.manage", "core.member.read"})
    admin, target = person(db, tenant_a), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await signed_in(app, tenant_a, admin)
        await app.step_up(browser, admin)
        assert (await browser.get("/core/members")).status_code == 200
        execute(db, "UPDATE core.tenant_membership SET status = 'suspended' WHERE id = %s", admin.membership_id)
        assert (await browser.get("/core/members")).status_code == 200  # هنوز در کش
        critical = await browser.patch(f"/core/members/{target.membership_id}", {"status": "suspended"}, version=1)
        assert critical.status_code == 401, critical.text
        assert (await browser.get("/core/members")).status_code == 404  # رد شدن، کش را هم پاک کرد
    assert value(db, "SELECT status FROM core.tenant_membership WHERE id = %s", target.membership_id) == "active"


def test_a_recent_second_factor_is_at_most_15_minutes_old() -> None:
    now = datetime.now(UTC)  # noqa: TID251 — همان ساعت سیستمی که نگهبان می‌خواند
    context = RequestContext(request_id="t", tenant=None, principal=Principal("user", UUID(int=7)))
    require_recent_mfa(replace(context, mfa_at=now - timedelta(minutes=14, seconds=59)))
    for old in (None, now - timedelta(minutes=15, seconds=1)):
        with pytest.raises(ProblemError) as caught:
            require_recent_mfa(replace(context, mfa_at=old))
        assert caught.value.code is ErrorCode.AUTH_MFA_STEP_UP_REQUIRED


# ---------------------------------------------------------------- رفتن به کسب‌وکار دیگر


async def test_the_handoff_moves_a_browser_to_the_host_of_another_workspace(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    enter(db, tenant_b, who.user_id)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        here = await signed_in(app, tenant_a, who)
        switched = (await here.post("/auth/switch-tenant", {"tenant_id": str(tenant_b.id)})).json()
        token = switched["handoff_token"]
        assert (switched["status"], switched["expires_in"], switched["session"]) == ("handoff", 60, None)

        as_cookie = await app.browser(tenant_b.ref)
        as_cookie.cookies = {SESSION: token}
        assert not await alive(as_cookie)  # توکن تحویل خودش نشست نیست
        wrong_host = await app.browser(tenant_a.ref)
        assert (await wrong_host.post("/auth/session-handoff", {"handoff_token": token})).status_code == 401

        there = [await app.browser(tenant_b.ref) for _ in range(4)]
        answers = await race(4, lambda n: there[n].post("/auth/session-handoff", {"handoff_token": token}))
        statuses = [getattr(a, "status_code", 0) for a in answers]
        assert sorted(statuses) == [200, 401, 401, 401]
        winner = there[statuses.index(200)]
        assert (await winner.get("/me")).json()["tenant"]["id"] == str(tenant_b.id)
        assert (await winner.get("/me")).json()["session"]["idle_timeout_seconds"] == 1800
        assert (await here.get("/me")).json()["tenant"]["id"] == str(tenant_a.id)
        replay = await app.browser(tenant_b.ref)
        assert (await replay.post("/auth/session-handoff", {"handoff_token": token})).status_code == 401


async def test_the_handoff_lives_sixty_seconds_and_never_longer_than_the_source(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    enter(db, tenant_b, who.user_id)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        here = await signed_in(app, tenant_a, who)
        execute(
            db,
            "UPDATE core.user_session SET absolute_expires_at = now() + interval '10 minutes' WHERE user_id = %s",
            who.user_id,
        )
        target = {"tenant_id": str(tenant_b.id)}
        late = (await here.post("/auth/switch-tenant", target)).json()["handoff_token"]
        execute(
            db,
            "UPDATE core.user_session SET last_seen_at = now() - interval '60 seconds'"
            " WHERE user_id = %s AND active_tenant_id = %s",
            who.user_id,
            tenant_b.id,
        )
        there = await app.browser(tenant_b.ref)
        assert (await there.post("/auth/session-handoff", {"handoff_token": late})).status_code == 401
        token = (await here.post("/auth/switch-tenant", target)).json()["handoff_token"]
        claimed = await there.post("/auth/session-handoff", {"handoff_token": token})
        assert claimed.status_code == 200, claimed.text
        left = datetime.fromisoformat(claimed.json()["expires_at"]) - datetime.now(UTC)  # noqa: TID251 — ساعت واقعی
        assert left <= timedelta(minutes=10)


async def test_a_handoff_link_cannot_sign_someone_into_another_account(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    attacker, victim = person(db, tenant_a), person(db, tenant_b)
    enter(db, tenant_b, attacker.user_id)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        mallory = await signed_in(app, tenant_a, attacker)
        token = (await mallory.post("/auth/switch-tenant", {"tenant_id": str(tenant_b.id)})).json()["handoff_token"]
        browser = await signed_in(app, tenant_b, victim)
        assert (await browser.post("/auth/session-handoff", {"handoff_token": token})).status_code == 401
        assert (await browser.get("/me")).json()["id"] == str(victim.user_id)


async def test_a_workspace_i_do_not_belong_to_does_not_exist(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        here = await signed_in(app, tenant_a, who)
        response = await here.post("/auth/switch-tenant", {"tenant_id": str(tenant_b.id)})
        assert (response.status_code, response.json()["code"]) == (404, "core.tenant.not_found")
        moved = await app.browser(
            tenant_b.ref
        )  # کوکی `__Host-` به میزبان دیگر نمی‌رود؛ اگر کسی آن را ببرد هم کار نمی‌کند
        moved.cookies = dict(here.cookies)
        carried = await moved.get("/me")
        assert (carried.status_code, carried.json()["code"]) == (404, "core.tenant.not_found")
