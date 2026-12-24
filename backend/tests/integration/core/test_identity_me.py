"""`/me`: نمایه، کسب‌وکارها، نشست‌ها و رخدادهای امنیتی خود کاربر."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from tests.support.database import Database
from tests.support.identity import enrol, enter, execute, person, sign_in, signing_in, unlimited, value
from tests.support.identity_devices import CASHIER, pin_login, seat, set_pin, working_till
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant, set_status

from hesabketab.kernel.context import TenantStatus
from hesabketab.kernel.security.local_keys import KekState, LocalKeyManager
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

type Allow = Callable[..., object]


async def test_profile_is_read_and_changed_with_its_version(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a, "پروفایل")
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who, strong=False)
        me = (await browser.get("/me")).json()
        assert (me["display_name"], me["phone"], me["kind"]) == ("کاربر پروفایل", who.phone, "human")
        assert (me["has_password"], me["totp_enabled"], me["recovery_codes"]) == (True, False, False)
        assert me["tenant"]["membership_id"] == str(who.membership_id)
        renamed = await browser.patch("/me", {"display_name": "  كاربر تازه  "}, version=me["row_version"])
        assert renamed.status_code == 200, renamed.text
        assert renamed.json()["display_name"] == "کاربر تازه"  # ی و ک فارسی و بی فاصلهٔ دو سو
        stale = await browser.patch("/me", {"locale": "en-US"}, version=me["row_version"])
        assert (stale.status_code, stale.json()["code"]) == (412, "core.concurrency.stale")
        for bad in ({"display_name": ""}, {"locale": "de-DE"}, {"kind": "service"}):
            assert (await browser.patch("/me", bad, version=renamed.json()["row_version"])).status_code == 422, bad
        # نویسهٔ جهت‌دهندهٔ پنهان در نام نمی‌ماند، وگرنه نام در فهرست اعضا چیز دیگری دیده می‌شد
        hidden = await browser.patch("/me", {"display_name": "a\u202eb"}, version=renamed.json()["row_version"])
        assert hidden.json()["display_name"] == "ab"
        english = await browser.patch("/me", {"locale": "en-US"}, version=hidden.json()["row_version"])
        assert english.json()["locale"] == "en-US"


async def test_my_workspaces_are_only_mine(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    alone, both = person(db, tenant_a), person(db, tenant_a)
    second = enter(db, tenant_b, both.user_id)
    async with signing_in(unlimited(app_settings), fake_sms, app_domain="hesab.example") as app:
        first = await sign_in(app, tenant_a, alone, strong=False)
        assert [t["id"] for t in (await first.get("/me/tenants")).json()["data"]] == [str(tenant_a.id)]
        browser = await sign_in(app, tenant_a, both, strong=False)
        mine = {t["id"]: t["host"] for t in (await browser.get("/me/tenants")).json()["data"]}
        assert mine == {str(t.id): f"{t.ref.slug}.hesab.example" for t in (tenant_a, tenant_b)}
        execute(db, "UPDATE core.tenant_membership SET status = 'suspended' WHERE id = %s", second)
        assert len((await browser.get("/me/tenants")).json()["data"]) == 1


async def test_my_lists_show_nothing_of_a_colleague(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who, colleague = person(db, tenant_a), person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        theirs = await sign_in(app, tenant_a, colleague, strong=False)
        browser = await sign_in(app, tenant_a, who, strong=False)
        for path in ("/me/sessions", "/me/security-events"):
            mine = {row["id"] for row in (await browser.get(path)).json()["data"]}
            other = {row["id"] for row in (await theirs.get(path)).json()["data"]}
            assert mine
            assert other
            assert not mine & other
        failed = await browser.get("/me/security-events?event=login_failed")
        assert failed.json()["data"] == []
        assert (await browser.get("/me/sessions?user_id=x")).status_code in {400, 422}
        anonymous = await app.browser(tenant_a.ref)
        for path in ("/me", "/me/tenants", "/me/sessions", "/me/security-events"):
            assert (await anonymous.get(path)).status_code == 401, path


async def test_my_account_still_works_in_a_read_only_workspace(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """اشتراک تمام‌شده داده را می‌بندد، نه حساب کاربر را: خروج از همه‌جا و بستن نشست همیشه باز است."""
    who = person(db, tenant_a)
    set_status(db, tenant_a, TenantStatus.READ_ONLY)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        here, lost = [await sign_in(app, tenant_a, who, strong=False) for _ in range(2)]
        lost_id = (await lost.get("/me")).json()["session"]["id"]
        assert (await here.call("DELETE", f"/me/sessions/{lost_id}")).status_code == 204
        version = (await here.get("/me")).json()["row_version"]
        assert (await here.patch("/me", {"display_name": "نام تازه"}, version=version)).status_code == 200
        assert (await here.post("/auth/logout-all")).status_code == 204
    assert (
        value(db, "SELECT count(*) FROM core.user_session WHERE user_id = %s AND revoked_at IS NULL", who.user_id) == 0
    )


@pytest.mark.inv("INV-IAM-16")
async def test_inv_iam_16_an_ended_session_cannot_change_the_profile(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    """نشست در فرایند دیگری بسته شده و کش این فرایند هنوز آن را زنده می‌داند."""
    allow_permissions({"core.member.read"})
    who = person(db, tenant_a, "پیشین")
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, who, strong=False)
        version = (await browser.get("/me")).json()["row_version"]
        execute(
            db,
            "UPDATE core.user_session SET revoked_at = now(), revoke_reason = 'test' WHERE user_id = %s",
            who.user_id,
        )
        assert (await browser.get("/core/members")).status_code == 200  # کش
        assert (await browser.patch("/me", {"display_name": "مهاجم"}, version=version)).status_code == 401
        for path in ("/me", "/me/tenants", "/me/sessions", "/me/security-events"):
            assert (await browser.get(path)).status_code == 401, path
    assert value(db, "SELECT display_name FROM core.app_user WHERE id = %s", who.user_id) == "کاربر پیشین"


@pytest.mark.inv("INV-IAM-06")
async def test_inv_iam_06_a_till_session_sees_only_who_is_seated(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, allow_permissions: Allow
) -> None:
    """PIN چهار رقمی پای صندوق مشترک حساب شخصی را باز نمی‌کند: نه نام عوض می‌شود، نه شماره، نشست‌ها و کسب‌وکارهای دیگر
    دیده می‌شود."""
    allow_permissions(CASHIER)
    cashier = person(db, tenant_a, "صندوق‌دار")
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await sign_in(app, tenant_a, cashier, strong=False)
        await set_pin(browser, cashier)
        till = await working_till(app, browser, tenant_a)
        seated = seat(app, till, await pin_login(till, cashier.membership_id))
        shown = await seated.get("/me")
        assert shown.status_code == 200, shown.text
        me = shown.json()
        assert me["display_name"] == "کاربر صندوق‌دار"
        assert me["tenant"]["membership_id"] == str(cashier.membership_id)
        assert me["session"]["client_kind"] == "pos"
        personal = ("phone", "email", "has_password", "totp_enabled", "recovery_codes")
        assert [me[name] for name in personal] == [None] * len(personal)
        headers = {"If-Match": f'"{me["row_version"]}"'}
        attempts = [
            await seated.call("PATCH", "/me", {"display_name": "رهگذر"}, headers=headers),
            await seated.get("/me/tenants"),
            await seated.get("/me/sessions"),
            await seated.get("/me/security-events"),
        ]
        assert [(a.status_code, a.json()["code"]) for a in attempts] == [(403, "core.auth.forbidden")] * 4
        full = (await browser.get("/me")).json()
        assert (full["phone"], full["has_password"]) == (cashier.phone, True)


async def test_replaced_recovery_codes_have_their_own_name_in_the_list(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, tmp_path: Path
) -> None:
    """صاحب حساب باید ببیند کدهای بازیابی عوض شده‌اند، نه این‌که رمزساز دوباره فعال شده است."""
    who = person(db, tenant_a)
    totp_keys = LocalKeyManager(bytes(range(32)), KekState(tmp_path / "keks.json"))
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: totp_keys) as app:
        enrolled = await enrol(app, tenant_a, who)
        replaced = await enrolled.browser.post("/auth/recovery-codes")
        assert replaced.status_code == 200, replaced.text

        async def listed(query: str) -> list[str]:
            answer = await enrolled.browser.get(f"/me/security-events?{query}")
            assert answer.status_code == 200, answer.text
            return [row["event"] for row in answer.json()["data"]]

        assert (await listed("limit=2"))[0] == "recovery_codes_replaced"
        assert await listed("event=recovery_codes_replaced") == ["recovery_codes_replaced"]
        assert await listed("event=totp_enabled") == ["totp_enabled"]
        assert (await enrolled.browser.get("/me/security-events?event=nothing")).status_code == 422
