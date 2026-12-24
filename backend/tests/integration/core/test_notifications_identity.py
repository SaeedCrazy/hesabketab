"""درزهای هویت با پیام (برنامهٔ فاز ۱ §S04 و §S07): کد ورود بی اعتبار و بی صف، خبر ورود تازه، و دعوت با ایمیل."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import httpx
import pytest
from structlog.testing import capture_logs
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.identity import (
    IdentityApp,
    execute,
    invite,
    person,
    sign_in,
    signing_in,
    unlimited,
    value,
)
from tests.support.notifications import grant_sms_credit
from tests.support.runtime import rows
from tests.support.settings import scoped, store
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant, fake_mobile, set_status

from hesabketab.core.domain.settings import Level, SettingScope
from hesabketab.core.infra.identity_sms import SmsRefusedError
from hesabketab.core.infra.notifications_runtime import configure_services, service_runtime
from hesabketab.integrations.api.email import FakeEmailSender
from hesabketab.kernel.context import TenantStatus
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db
Allow = Callable[..., object]


@asynccontextmanager
async def prepaid(settings: Settings, sms: FakeSms, email: FakeEmailSender | None = None) -> AsyncIterator[IdentityApp]:
    """همان برنامه، با اعتبار پیش‌خرید نصب ابری."""
    async with signing_in(unlimited(settings), sms) as app:
        real = service_runtime()
        cloud = real.settings.model_copy(update={"deployment": "saas"})
        outer = configure_services(replace(real, settings=cloud, email=email))
        try:
            yield app
        finally:
            await app.runtime.sms.drain()
            configure_services(outer)


def sms_events(db: Database, tenant: SeedTenant) -> list[dict[str, Any]]:
    sql = "SELECT payload FROM core.outbox_event WHERE tenant_id = %s AND event_type = 'core.sms.sent' ORDER BY id"
    return [row["payload"] for row in rows(db, sql, tenant.id)]


def spent(db: Database, tenant: SeedTenant) -> int:
    sql = "SELECT coalesce(sum((params->>'_sms_parts')::int), 0) FROM core.notification WHERE tenant_id = %s"
    return int(value(db, sql, tenant.id))


@pytest.mark.inv("INV-NTF-03")
async def test_the_login_code_goes_out_without_credit_and_past_a_long_queue(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """اعتبار صفر است و هزار پیامک در صف. کد ورود از هیچ‌کدام رد نمی‌شود و از اعتبار هم کم نمی‌کند."""
    who = person(db, tenant_a)
    grant_sms_credit(db, tenant_a, 0)
    execute(
        db,
        "INSERT INTO core.job (tenant_id, queue, kind, payload) SELECT %s, 'notify', 'core.notification.send',"
        " jsonb_build_object('notification_id', uuidv7()) FROM generate_series(1, 1000)",
        tenant_a.id,
    )
    try:
        async with prepaid(app_settings, fake_sms) as app:
            browser = await app.browser(tenant_a.ref)
            asked = await browser.post("/auth/otp/request", {"purpose": "login", "phone": who.phone})
            code = await app.code_for(who.phone)
            body = {"challenge": asked.json()["challenge"], "code": code}
            assert (await browser.post("/auth/otp/verify", body)).status_code == 200
    finally:
        execute(
            db,
            "UPDATE core.job SET status = 'cancelled', finished_at = now() WHERE tenant_id = %s AND status = 'queued'",
            tenant_a.id,
        )
    assert sms_events(db, tenant_a) == [{"notification_id": None, "parts": 1, "security": True}]
    assert spent(db, tenant_a) == 0


@pytest.mark.inv("INV-IAM-14")
async def test_no_code_link_or_number_is_left_behind(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    boss, guest = person(db, tenant_a, owner=True), fake_mobile()
    grant_sms_credit(db, tenant_a, 10)
    with capture_logs() as logs:
        async with prepaid(app_settings, fake_sms) as app:
            admin = await sign_in(app, tenant_a, boss)
            assert (await invite(admin, guest)).status_code == 201
    codes = [m.params["code"] for m in fake_sms.sent if m.pattern == "otp"]
    links = [m.params["link"] for m in fake_sms.sent if m.pattern == "invitation"]
    assert codes
    assert links
    secrets = [*codes, *links, *(link.split("#")[1] for link in links), guest, boss.phone]
    for table in ("core.job", "core.outbox_event", "core.notification", "core.audit_log"):
        text = " ".join(
            str(row) for row in rows(db, f"SELECT t::text FROM {table} t WHERE tenant_id = %s", tenant_a.id)
        )
        found = [secret for secret in secrets if f"'{secret}'" in text or f'"{secret}"' in text]
        assert not found, table
    assert not [secret for secret in secrets if secret in str(logs)]


@pytest.mark.inv("INV-NTF-03")
async def test_an_invitation_uses_the_credit_of_the_business(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    boss = person(db, tenant_a, owner=True)
    grant_sms_credit(db, tenant_a, 3)
    async with prepaid(app_settings, fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        created = (await invite(admin, fake_mobile())).json()
        await app.runtime.sms.drain()
    assert sms_events(db, tenant_a)[-1]["security"] is False
    parts = sms_events(db, tenant_a)[-1]["parts"]
    assert parts >= 2  # پیوند در یک بخش پیام فارسی جا نمی‌شود
    assert spent(db, tenant_a) == parts
    (row,) = rows(db, "SELECT * FROM core.notification WHERE dedupe_key = %s", f"core.invitation:{created['id']}")
    assert (row["status"], row["recipient_address"], row["rendered_body"]) == ("sent", None, None)
    told = "SELECT count(*) FROM core.notification WHERE tenant_id = %s AND template_code = 'core.sms_credit_low'"
    assert value(db, told, tenant_a.id) >= 1  # ۲ از ۳ یا بیشتر از آستانه گذشته است؛ مالکان می‌دانند


@pytest.mark.inv("INV-NTF-03")
async def test_an_invitation_without_credit_is_refused_and_says_why(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    """پیامک دعوت عادی است: بی اعتبار نه می‌رود و نه بی‌صدا گم می‌شود. ایمیل اعتبار نمی‌خواهد."""
    boss, email = person(db, tenant_a, owner=True), FakeEmailSender("test")
    grant_sms_credit(db, tenant_a, 0)
    async with prepaid(app_settings, fake_sms, email) as app:
        admin = await sign_in(app, tenant_a, boss)
        refused = await invite(admin, fake_mobile())
        assert (refused.status_code, refused.json()["code"]) == (409, "core.notification.sms_credit_exhausted")
        assert (await invite(admin, fake_mobile(), channel="email", email="a@shop.example")).status_code == 201
    assert not [m for m in fake_sms.sent if m.pattern == "invitation"]
    assert value(db, "SELECT count(*) FROM core.membership_invitation WHERE tenant_id = %s", tenant_a.id) == 1
    assert spent(db, tenant_a) == 0


@pytest.mark.inv("INV-NTF-03")
async def test_invitations_at_once_never_pass_the_cap(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    boss = person(db, tenant_a, owner=True)
    grant_sms_credit(db, tenant_a, 5)
    async with prepaid(app_settings, fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        answers = await race(4, lambda _: invite(admin, fake_mobile()))
    codes = sorted(a.status_code for a in answers if isinstance(a, httpx.Response))
    each = spent(db, tenant_a) // codes.count(201)
    assert codes == sorted([201] * (5 // each) + [409] * (4 - 5 // each))
    assert len([m for m in fake_sms.sent if m.pattern == "invitation"]) == codes.count(201)
    assert spent(db, tenant_a) <= 5


async def test_an_invitation_that_did_not_go_out_gives_its_credit_back(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    boss = person(db, tenant_a, owner=True)
    grant_sms_credit(db, tenant_a, 5)
    async with prepaid(app_settings, fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        fake_sms.fail_with = SmsRefusedError("no")
        assert (await invite(admin, fake_mobile())).status_code == 201
    assert spent(db, tenant_a) == 0
    (row,) = rows(db, "SELECT status FROM core.notification WHERE template_code = 'core.invitation' AND tenant_id = %s", tenant_a.id)  # fmt: skip # noqa: E501
    assert row["status"] == "failed"


async def test_a_new_session_is_told_to_its_owner(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        assert (await browser.login(who)).status_code == 200
        desktop = await app.native(tenant_a.ref)
        assert (await desktop.login(who)).status_code == 200
        wrong = await browser.post("/auth/login", {"login": who.phone, "password": "x" * 12})
        assert wrong.status_code == 401
    told = rows(
        db,
        "SELECT rendered_body FROM core.notification WHERE recipient_user_id = %s AND template_code = 'core.new_login'"
        " ORDER BY id",
        who.user_id,
    )
    assert ["مرورگر" in row["rendered_body"] for row in told] == [True, False]
    assert "برنامهٔ ویندوز" in told[1]["rendered_body"]


@pytest.mark.parametrize("status", [TenantStatus.READ_ONLY, TenantStatus.SUSPENDED])
async def test_a_business_that_cannot_write_still_lets_its_people_in(
    status: TenantStatus, app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    set_status(db, tenant_a, status)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        assert (await browser.login(who)).status_code == 200
        asked = await browser.post("/auth/otp/request", {"purpose": "login", "phone": who.phone})
        body = {"challenge": asked.json()["challenge"], "code": await app.code_for(who.phone)}
        assert (await browser.post("/auth/otp/verify", body)).status_code == 200
    assert not rows(db, "SELECT 1 FROM core.notification WHERE tenant_id = %s", tenant_a.id)


async def test_an_invitation_by_email_still_asks_the_mobile_number(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    boss, guest, email = person(db, tenant_a, owner=True), fake_mobile(), FakeEmailSender("test")
    async with prepaid(app_settings, fake_sms, email) as app:
        admin = await sign_in(app, tenant_a, boss)
        created = await invite(admin, guest, channel="email", email=" New.Colleague@Shop.Example ")
        assert created.status_code == 201, created.text
        await app.runtime.sms.drain()
        (message,) = email.sent
        assert message.to == "new.colleague@shop.example"
        assert not [m for m in fake_sms.sent if m.to == guest]
        token = message.body.split("#")[1].split("\n")[0]
        visitor = await app.browser(tenant_a.ref)
        asked = await visitor.post("/auth/otp/request", {"purpose": "invitation", "token": token})
        body = {"challenge": asked.json()["challenge"], "code": await app.code_for(guest)}  # به موبایل می‌رود
        assert (await visitor.post("/auth/otp/verify", body)).status_code == 200
        accepted = await visitor.post(
            f"/core/members/invitations/{created.json()['id']}/accept", {"token": token, "display_name": "نام خودم"}
        )
        assert accepted.status_code == 200, accepted.text
    (row,) = rows(
        db, "SELECT channel, i::text AS whole FROM core.membership_invitation i WHERE id = %s", created.json()["id"]
    )
    assert row["channel"] == "email"
    assert "shop.example" not in row["whole"]


async def test_an_email_invitation_speaks_the_language_of_the_business(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    boss, email = person(db, tenant_a, owner=True), FakeEmailSender("test")
    with scoped(db, tenant_a.id) as conn:
        store(conn, tenant_a.id, "core.locale", SettingScope(Level.TENANT), "en-US")
    async with prepaid(app_settings, fake_sms, email) as app:
        admin = await sign_in(app, tenant_a, boss)
        assert (await invite(admin, fake_mobile(), channel="email", email="a@shop.example")).status_code == 201
        await app.runtime.sms.drain()
    (message,) = email.sent
    assert message.subject == "Invitation to HesabKetab"
    assert "open the link below" in message.body
    assert "{link}" not in message.body


async def test_an_email_invitation_needs_a_working_channel_and_address(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, members_can: Allow
) -> None:
    boss = person(db, tenant_a, owner=True)
    async with prepaid(app_settings, fake_sms) as app:
        admin = await sign_in(app, tenant_a, boss)
        off = await invite(admin, fake_mobile(), channel="email", email="a@shop.example")
        assert (off.status_code, off.json()["code"]) == (409, "core.notification.channel_off")
        for body in (
            {"channel": "email"},
            {"email": "a@shop.example"},
            {"channel": "email", "email": "not an address"},
        ):
            assert (await invite(admin, fake_mobile(), **body)).status_code == 422
    assert not rows(db, "SELECT 1 FROM core.membership_invitation WHERE tenant_id = %s", tenant_a.id)
