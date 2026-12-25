"""کد یک‌بارمصرف پیامکی از راه HTTP (INV-IAM-14): حدس، تکرار، انقضا، چند درخواست هم‌زمان و جاهایی که کد نباید باشد."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import structlog
from sqlalchemy import func, select
from structlog.testing import capture_logs
from tests.support.clock import FrozenClock
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.http import fresh_loggers
from tests.support.identity import Browser, IdentityApp, enter, execute, person, signing_in, unlimited, value
from tests.support.problems import without_ids
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant, fake_mobile

from hesabketab.core.domain.identity_login import LoginId
from hesabketab.core.domain.identity_policy import OTP_MAX_ATTEMPTS, OTP_TTL
from hesabketab.core.infra import identity_sms
from hesabketab.core.infra.identity_store import close_challenge, insert_challenge, lock_challenge, resolve_login
from hesabketab.core.infra.identity_store import verify_phone as mark_verified
from hesabketab.kernel.context import Principal, RequestContext, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-IAM-14")]

PERSIAN = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


async def ask(app: IdentityApp, browser: Browser, phone: str) -> tuple[str, str]:
    """(challenge، کد) برای ورود."""
    response = await browser.post("/auth/otp/request", {"purpose": "login", "phone": phone})
    assert response.status_code == 202, response.text
    return response.json()["challenge"], await app.code_for(phone)


async def verify(browser: Browser, challenge: str, code: str) -> httpx.Response:
    return await browser.post("/auth/otp/verify", {"challenge": challenge, "code": code})


def wrong(code: str) -> str:
    return f"{(int(code) + 1) % 10**6:06d}"


async def test_a_code_signs_in_once(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        for written in (f"0098{who.phone[1:]}", who.phone.translate(PERSIAN)):
            challenge, code = await ask_written(app, browser, written, who.phone)
            assert len(code) == 6
            assert (await verify(browser, challenge, f" {code[:3]} {code[3:]}".translate(PERSIAN))).status_code == 200
            again = await verify(browser, challenge, code)
            assert (again.status_code, again.json()["code"]) == (422, "core.identity.otp_invalid")
    sent = value(db, "SELECT count(*) FROM core.otp_challenge WHERE user_id = %s", who.user_id)
    assert (sent, len(fake_sms.sent)) == (2, 2)


async def ask_written(app: IdentityApp, browser: Browser, written: str, phone: str) -> tuple[str, str]:
    response = await browser.post("/auth/otp/request", {"purpose": "login", "phone": written})
    return response.json()["challenge"], await app.code_for(phone)


async def test_the_same_code_in_parallel_opens_one_session(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browsers = [await app.browser(tenant_a.ref) for _ in range(6)]
        challenge, code = await ask(app, browsers[0], who.phone)
        answers = await race(6, lambda n: verify(browsers[n], challenge, code))
    assert sorted(getattr(a, "status_code", 0) for a in answers) == [200] + [422] * 5
    assert value(db, "SELECT count(*) FROM core.user_session WHERE user_id = %s", who.user_id) == 1


async def test_the_sixth_attempt_is_refused_even_when_it_is_right(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browsers = [await app.browser(tenant_a.ref) for _ in range(OTP_MAX_ATTEMPTS + 3)]
        challenge, code = await ask(app, browsers[0], who.phone)
        bad = wrong(code)
        # حدس‌های هم‌زمان هم یکی‌یکی شمرده می‌شوند
        answers = await race(len(browsers), lambda n: verify(browsers[n], challenge, bad))
        assert {getattr(a, "status_code", 0) for a in answers} == {422}
        assert (await verify(browsers[0], challenge, code)).status_code == 422
    attempts = value(db, "SELECT attempts FROM core.otp_challenge WHERE user_id = %s", who.user_id)
    assert attempts == OTP_MAX_ATTEMPTS


async def test_new_codes_do_not_buy_new_guesses(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    """ده حدس نادرست در یک ساعت روی هر چند challenge؛ پس از آن کد درست هم نمی‌پذیرد."""
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        for _ in range(3):
            challenge, code = await ask(app, browser, who.phone)
            for _ in range(4):
                assert (await verify(browser, challenge, wrong(code))).status_code == 422
        challenge, code = await ask(app, browser, who.phone)
        assert (await verify(browser, challenge, code)).status_code == 422
        total = value(db, "SELECT sum(attempts) FROM core.otp_challenge WHERE user_id = %s", who.user_id)
        assert total == 10


async def test_a_newer_code_replaces_the_older_one(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        first, old = await ask(app, browser, who.phone)
        second, new = await ask(app, browser, who.phone)
        assert (await verify(browser, first, old)).status_code == 422
        assert (await verify(browser, second, new)).status_code == 200
    consumed = "SELECT count(*) FROM core.otp_challenge WHERE user_id = %s AND consumed_at IS NOT NULL"
    assert value(db, consumed, who.user_id) == 1  # کد کنارگذاشته گواه مالکیت شماره نیست


async def test_a_code_dies_at_exactly_120_seconds(db_router: DbRouter, db: Database, tenant_a: SeedTenant) -> None:
    """مرز دقیق خود شرط برنامه: در تراکنشی که `now()` آن همان لحظهٔ پایان است کد باز نیست و یک میکروثانیه پیش از آن
    هست."""
    who = person(db, tenant_a)
    me = RequestContext(request_id="t", tenant=None, principal=Principal("user", who.user_id))
    ends = "UPDATE core.otp_challenge SET expires_at = %s, created_at = %s WHERE id = %s"
    outcomes = {}
    for left in (timedelta(0), timedelta(microseconds=1)):
        challenge = uuid4()
        async with unit_of_work(me, TxMode.WRITE) as uow:
            row = {
                "id": challenge,
                "user_id": who.user_id,
                "purpose": "login",
                "channel": "sms",
                "destination": who.phone,
                "code_hash": bytes(32),
                "max_attempts": 5,
            }
            await insert_challenge(uow, row, ttl=OTP_TTL)
        async with unit_of_work(me, TxMode.WRITE) as uow:
            now = await uow.session.scalar(select(func.now()))
            assert now is not None
            with db.admin() as conn:
                conn.execute("SET session_replication_role = replica")
                conn.execute(ends, (now + left, now + left - OTP_TTL, challenge))
            found = await lock_challenge(uow, challenge)
            assert found is not None
            await close_challenge(uow, challenge, correct=True)
        spent = value(db, "SELECT consumed_at IS NOT NULL FROM core.otp_challenge WHERE id = %s", challenge)
        outcomes[left] = (found.open, spent)
    assert outcomes == {timedelta(0): (False, False), timedelta(microseconds=1): (True, True)}


async def test_the_ticket_also_dies_at_120_seconds(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, frozen_clock: FrozenClock
) -> None:
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms, clock=frozen_clock) as app:
        browser = await app.browser(tenant_a.ref)
        challenge, code = await ask(app, browser, who.phone)
        frozen_clock.advance(OTP_TTL)
        assert (await verify(browser, challenge, code)).status_code == 422
        frozen_clock.advance(-timedelta(milliseconds=1))
        assert (await verify(browser, challenge, code)).status_code == 200


async def test_one_code_a_minute_whether_the_number_is_known_or_not(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(app_settings, fake_sms) as app:
        shapes = []
        for phone in (who.phone, fake_mobile()):
            browsers = [await app.browser(tenant_a.ref) for _ in range(2)]
            answers = [await b.post("/auth/otp/request", {"purpose": "login", "phone": phone}) for b in browsers]
            assert [a.status_code for a in answers] == [202, 429]
            first = answers[0].json()
            shapes.append((first["expires_in"], len(first["challenge"]), set(first)))
        assert shapes[0] == shapes[1]
        assert shapes[0][0] == 120
        await app.runtime.sms.drain()
    assert [m.to for m in fake_sms.sent] == [who.phone]


async def test_someone_who_is_not_a_member_gets_no_sms(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(app_settings, fake_sms) as app:
        browser = await app.browser(tenant_b.ref)
        response = await browser.post("/auth/otp/request", {"purpose": "login", "phone": who.phone})
        assert response.status_code == 202
        await app.runtime.sms.drain()
        refused = await verify(browser, response.json()["challenge"], "123456")
        assert refused.json()["code"] == "core.identity.otp_invalid"
    assert fake_sms.sent == []


async def test_a_code_of_one_workspace_does_not_open_another(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    enter(db, tenant_b, who.user_id)
    async with signing_in(app_settings, fake_sms) as app:
        challenge, code = await ask(app, await app.browser(tenant_a.ref), who.phone)
        assert (await verify(await app.browser(tenant_b.ref), challenge, code)).status_code == 422
        assert (await verify(await app.browser(tenant_a.ref), challenge, code)).status_code == 200


async def test_a_malformed_number_is_a_validation_error(
    app_settings: Settings, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    async with signing_in(app_settings, fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        response = await browser.post("/auth/otp/request", {"purpose": "login", "phone": "02122334455"})
    assert response.status_code == 422
    assert [(e["pointer"], e["code"]) for e in response.json()["errors"]] == [("/phone", "core.identity.phone_invalid")]


async def test_a_code_exists_only_in_the_message(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    fake_sms: FakeSms,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """نه در لاگ، نه در هیچ جدولی (outbox، اعلان، ممیزی، idempotency، رخداد امنیتی) و نه در پاسخ."""
    since = next_transaction(db)
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        fresh_loggers(monkeypatch)
        monkeypatch.setattr(identity_sms, "log", structlog.get_logger("identity_sms"))
        browser = await app.browser(tenant_a.ref)
        with capture_logs() as logs:
            asked = await browser.call(
                "POST",
                "/auth/otp/request",
                {"purpose": "login", "phone": who.phone},
                headers={"Idempotency-Key": "k" * 24},
            )
            code = await app.code_for(who.phone)
            answered = await verify(browser, asked.json()["challenge"], wrong(code))
            entered = await verify(browser, asked.json()["challenge"], code)
        assert entered.status_code == 200
        assert code not in without_ids(repr(logs))
        assert who.phone not in repr(logs)
        assert code not in without_ids(asked.text + answered.text + entered.text)
        assert holding(db, code, since) == []
        assert holding(db, who.phone, since) == ["otp_challenge", "user_login_identifier"]


def next_transaction(db: Database) -> int:
    with db.admin() as conn:
        row = conn.execute("SELECT pg_current_xact_id()::text::int8").fetchone()
    assert row is not None
    return int(str(row[0]))


def holding(db: Database, text: str, since: int) -> list[str]:
    """جدول‌های `core` که ردیفی نوشته‌شده از تراکنش `since` به بعد این متن را دارد.

    شش رقم در صدها هزار ردیف آزمون‌های دیگر تصادفی هم پیدا می‌شود؛ شناسه و bytea هم که متن خوانا ندارند کنار می‌روند.
    """
    unreadable = r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}|\\+x[0-9a-f]+"
    with db.admin() as conn:
        tables = conn.execute(
            "SELECT relname FROM pg_class WHERE relnamespace = 'core'::regnamespace AND relkind = 'r'"
            " AND NOT relispartition UNION SELECT relname FROM pg_class"
            " WHERE relnamespace = 'core'::regnamespace AND relkind = 'p' ORDER BY 1"
        ).fetchall()
        found = []
        for (table,) in tables:
            row = conn.execute(
                f'SELECT EXISTS (SELECT FROM core."{table}" t WHERE t.xmin::text::int8 >= %s'
                " AND strpos(regexp_replace(t::text, %s, '', 'g'), %s) > 0)".encode(),
                (since, unreadable, text),
            ).fetchone()
            if row is not None and row[0]:
                found.append(str(table))
    return found


async def test_a_failed_provider_does_not_change_the_answer(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, monkeypatch: pytest.MonkeyPatch
) -> None:
    who = person(db, tenant_a)
    fake_sms.fail_with = RuntimeError(f"provider refused {who.phone}")
    async with signing_in(app_settings, fake_sms) as app:
        fresh_loggers(monkeypatch)
        monkeypatch.setattr(identity_sms, "log", structlog.get_logger("identity_sms"))
        browser = await app.browser(tenant_a.ref)
        with capture_logs() as logs:
            response = await browser.post("/auth/otp/request", {"purpose": "login", "phone": who.phone})
            assert response.status_code == 202
            await app.runtime.sms.drain()
    assert "sms_not_delivered" in {entry["event"] for entry in logs}
    assert who.phone not in repr(logs)


# ---------------------------------------------------------------- شناسهٔ تأییدنشده


async def test_only_a_verified_identifier_resolves_and_needs_a_code(
    db_router: DbRouter, db: Database, tenant_a: SeedTenant, ctx_for: Callable[..., RequestContext]
) -> None:
    who = person(db, tenant_a)
    phone = fake_mobile()
    execute(
        db, "INSERT INTO core.user_login_identifier (user_id, kind, value) VALUES (%s, 'phone', %s)", who.user_id, phone
    )
    login = LoginId("phone", phone)

    async def resolved() -> UUID | None:
        anonymous = RequestContext(request_id="t", tenant=None, principal=Principal("anonymous", None))
        async with unit_of_work(anonymous, TxMode.READ) as uow:
            return await resolve_login(uow, login)

    me = ctx_for(who.member, tenant=None)
    assert await resolved() is None
    with pytest.raises(ProblemError) as caught:  # بی کد مصرف‌شدهٔ همان شماره، پایگاه داده تأیید را نمی‌پذیرد
        async with unit_of_work(me, TxMode.WRITE) as uow:
            await mark_verified(uow, who.user_id, phone)
    assert caught.value.code is ErrorCode.IDENTITY_UNVERIFIED
    assert await resolved() is None

    challenge = uuid4()
    async with unit_of_work(me, TxMode.WRITE) as uow:
        row: dict[str, Any] = {
            "id": challenge,
            "user_id": who.user_id,
            "purpose": "verify_phone",
            "channel": "sms",
            "destination": phone,
            "code_hash": bytes(32),
            "max_attempts": 5,
        }
        await insert_challenge(uow, row, ttl=OTP_TTL)
    execute(db, "UPDATE core.otp_challenge SET consumed_at = now() WHERE id = %s", challenge)
    async with unit_of_work(me, TxMode.WRITE) as uow:
        await mark_verified(uow, who.user_id, phone)
    assert await resolved() == who.user_id
