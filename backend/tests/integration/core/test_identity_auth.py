"""ورود با رمز، عامل دوم، تغییر و بازنشانی رمز از راه HTTP (۰۲ §۵.۲؛ INV-IAM-12)."""

from __future__ import annotations

import asyncio
import base64
import logging
import statistics
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.identity import (
    PASSWORD,
    Browser,
    Person,
    enrol,
    enter,
    events,
    execute,
    person,
    signing_in,
    totp_secret,
    unlimited,
    value,
)
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant, fake_mobile, set_status

from hesabketab.core.domain.identity_secrets import totp_code
from hesabketab.kernel.context import TenantStatus
from hesabketab.kernel.security.local_keys import KekState, LocalKeyManager
from hesabketab.kernel.settings import Settings

log = logging.getLogger(__name__)  # `--log-cli-level=INFO` عددهای آزمون زمان را نشان می‌دهد
pytestmark = pytest.mark.db

NEW_PASSWORD = "Zagros-Balut 3308"


@pytest.fixture
def keys(tmp_path: Path) -> LocalKeyManager:
    return LocalKeyManager(bytes(range(32)), KekState(tmp_path / "keks.json"))


def answer(response: httpx.Response) -> tuple[int, dict[str, Any], set[str]]:
    """آنچه کلاینت از یک شکست می‌بیند، بی شناسهٔ همان درخواست."""
    body = {k: v for k, v in response.json().items() if k not in {"request_id", "trace_id", "instance"}}
    return response.status_code, body, set(response.headers) - {"x-request-id", "traceparent"}


def refused(response: httpx.Response, code: str = "core.auth.invalid_credentials") -> None:
    assert response.json()["code"] == code, response.text
    assert "set-cookie" not in response.headers


# ---------------------------------------------------------------- رمز


async def test_a_browser_logs_in_and_reads_its_own_profile(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(app_settings, fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        response = await browser.login(who)
        assert response.status_code == 200, response.text
        session = response.json()["session"]
        assert response.json()["status"] == "ok"
        assert session["tenant_id"] == str(tenant_a.id)
        assert session["access_token"] is None  # توکن مرورگر فقط در کوکی است
        me = await browser.get("/me")
    assert me.status_code == 200, me.text
    assert me.json()["id"] == str(who.user_id)
    assert me.json()["phone"] == who.phone
    assert me.json()["tenant"]["id"] == str(tenant_a.id)
    assert me.json()["session"]["id"] == session["id"]
    assert events(db, who.user_id) == ["login_succeeded"]


async def test_a_mobile_number_is_accepted_the_way_people_write_it(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    national = who.phone[1:]
    persian = who.phone.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
    async with signing_in(app_settings, fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        for written in (f"+98{national}", f"0098 {national}", national, persian):
            response = await browser.post("/auth/login", {"login": written, "password": PASSWORD})
            assert response.status_code == 200, (written, response.text)


@pytest.mark.inv("INV-IAM-12")
async def test_inv_iam_12_every_refusal_is_the_same_answer(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    """کاربر ناشناخته، رمز نادرست، حساب قفل، غیرعضو، عضو معلق و شناسهٔ بدشکل: همان متن و همان دستورهای پایگاه داده."""
    known, locked, outsider, suspended = (person(db, tenant_a) for _ in range(4))
    foreigner = person(db, tenant_b)
    execute(
        db,
        "UPDATE core.user_credential SET failed_count = 9, locked_until = now() + interval '1 hour' WHERE user_id = %s",
        locked.user_id,
    )
    for left, status in ((outsider, "removed"), (suspended, "suspended")):
        execute(db, "UPDATE core.tenant_membership SET status = %s WHERE id = %s", status, left.membership_id)
    attempts = {
        "unknown": (fake_mobile(), PASSWORD),
        "wrong": (known.phone, "not the password"),
        "locked, wrong": (locked.phone, "not the password"),
        "locked, right": (locked.phone, PASSWORD),
        "another tenant": (foreigner.phone, PASSWORD),
        "removed": (outsider.phone, PASSWORD),
        "suspended": (suspended.phone, PASSWORD),
        "malformed": ("؟؟", PASSWORD),
    }
    answers, statements = {}, {}
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        for name, (login, password) in attempts.items():
            with sql_of_requests() as seen:
                response = await browser.post("/auth/login", {"login": login, "password": password})
            answers[name], statements[name] = answer(response), list(seen)
    assert answers["unknown"][0] == 401
    assert answers["unknown"][1]["code"] == "core.auth.invalid_credentials"
    assert {name for name, seen in answers.items() if seen != answers["unknown"]} == set()
    assert len(statements["unknown"]) > 5
    assert {name for name, seen in statements.items() if seen != statements["unknown"]} == set()


@contextmanager
def sql_of_requests() -> Iterator[list[str]]:
    """متن دستورهای پایگاه داده، بی پارامتر."""
    seen: list[str] = []

    def note(conn: Any, cursor: Any, statement: str, *_: Any) -> None:
        seen.append(statement)

    event.listen(Engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(Engine, "before_cursor_execute", note)


@pytest.mark.serial
@pytest.mark.inv("INV-IAM-12")
async def test_inv_iam_12_uniform_login_time(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    fake_sms: FakeSms,
) -> None:
    """۲۰۰ بار، درهم‌تنیده: اختلاف میانهٔ زمان پاسخ کمتر از ۱۰٪."""
    known, locked = person(db, tenant_a), person(db, tenant_a)
    lock = (
        "UPDATE core.user_credential SET failed_count = 9, locked_until = now() + interval '1 day' WHERE user_id = %s"
    )
    execute(db, lock, locked.user_id)
    unlock = "UPDATE core.user_credential SET failed_count = 0, locked_until = NULL WHERE user_id = %s"
    logins = {"unknown": fake_mobile(), "wrong": known.phone, "locked": locked.phone}
    taken: dict[str, list[float]] = {name: [] for name in logins}
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        await browser.post("/auth/login", {"login": fake_mobile(), "password": "x"})  # اتصال‌ها باز شوند
        for turn in range(200):
            execute(db, unlock, known.user_id)
            names = list(logins)
            for name in names[turn % 3 :] + names[: turn % 3]:
                started = time.perf_counter()
                response = await browser.post("/auth/login", {"login": logins[name], "password": f"wrong {turn}"})
                taken[name].append(time.perf_counter() - started)
                assert response.status_code == 401
    medians = {name: statistics.median(times) for name, times in taken.items()}
    log.info("login medians (ms): %s", {name: round(median * 1000, 1) for name, median in medians.items()})
    assert max(medians.values()) - min(medians.values()) < 0.10 * min(medians.values()), medians


async def test_five_failures_lock_and_a_locked_account_is_not_locked_longer(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    state = "SELECT (failed_count, round(extract(epoch FROM locked_until - now()) / 60))::text"
    state += " FROM core.user_credential WHERE user_id = %s"
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        for _ in range(4):
            refused(await browser.login(who, "wrong"))
        assert value(db, state, who.user_id) == "(4,)"
        refused(await browser.login(who, "wrong"))
        assert value(db, state, who.user_id) == "(5,1)"
        refused(await browser.login(who))  # رمز درست هم در قفل پذیرفته نیست
        refused(await browser.login(who, "wrong"))
        assert value(db, state, who.user_id) == "(5,1)"  # مهاجم قفل را بی‌پایان نمی‌کند
        execute(db, "UPDATE core.user_credential SET locked_until = now() WHERE user_id = %s", who.user_id)
        refused(await browser.login(who, "wrong"))
        assert value(db, state, who.user_id) == "(6,2)"  # قفل بعدی دو برابر است
        execute(db, "UPDATE core.user_credential SET locked_until = now() WHERE user_id = %s", who.user_id)
        assert (await browser.login(who)).status_code == 200
    assert value(db, state, who.user_id) == "(0,)"
    assert events(db, who.user_id).count("account_locked") == 4


async def test_parallel_failures_are_all_counted(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, monkeypatch: pytest.MonkeyPatch
) -> None:
    """هر چهار حدس با هم از سنجش رمز بیرون می‌آیند و با هم شمارنده را می‌خوانند؛ بی قفل حساب چند تای آن‌ها یکی شمرده
    می‌شد."""
    failed = "SELECT failed_count FROM core.user_credential WHERE user_id = %s"
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browsers = [await app.browser(tenant_a.ref) for _ in range(4)]
        verify, together = app.runtime.hasher.verify, asyncio.Barrier(4)

        async def held(stored: str | None, secret: str) -> bool:
            matches = await verify(stored, secret)
            await together.wait()
            return matches

        monkeypatch.setattr(app.runtime.hasher, "verify", held)
        for _ in range(3):
            who = person(db, tenant_a)
            answers = await race(4, partial(guess, browsers, who))
            assert [getattr(a, "status_code", a) for a in answers] == [401] * 4
            assert value(db, failed, who.user_id) == 4


async def guess(browsers: Sequence[Browser], who: Person, n: int) -> httpx.Response:
    return await browsers[n].login(who, "wrong")


async def test_a_login_during_a_password_change_does_not_use_the_old_password(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, monkeypatch: pytest.MonkeyPatch
) -> None:
    """رمز پیش از قفل سنجیده می‌شود. اگر در این میان رمز عوض شود، سنجش کهنه نشست نمی‌سازد."""
    who = person(db, tenant_a)
    async with signing_in(app_settings, fake_sms) as app:
        verify = app.runtime.hasher.verify

        async def slow(stored: str | None, secret: str) -> bool:
            matches = await verify(stored, secret)
            other = await app.runtime.hasher.hash(NEW_PASSWORD)
            execute(db, "UPDATE core.user_credential SET password_hash = %s WHERE user_id = %s", other, who.user_id)
            return matches

        monkeypatch.setattr(app.runtime.hasher, "verify", slow)
        refused(await (await app.browser(tenant_a.ref)).login(who))
    assert value(db, "SELECT count(*) FROM core.user_session WHERE user_id = %s", who.user_id) == 0


async def test_the_login_name_and_the_address_both_have_a_limit(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(app_settings, fake_sms) as app:
        one = await app.browser(tenant_a.ref)
        by_address = [(await one.login(person_like(who, fake_mobile()), "x")).status_code for _ in range(11)]
        assert by_address == [401] * 10 + [429]
        # همان شماره از نشانی‌های دیگر، با هر نوشتاری
        written = [who.phone, f"+98{who.phone[1:]}"]
        by_name = []
        for number in range(11):
            browser = await app.browser(tenant_a.ref)
            by_name.append(await browser.post("/auth/login", {"login": written[number % 2], "password": "x"}))
    assert [r.status_code for r in by_name] == [401] * 10 + [429]
    assert by_name[-1].json()["code"] == "core.rate_limit.exceeded"


def person_like(who: Person, phone: str) -> Person:
    return Person(who.member, who.membership_id, phone)


async def test_the_host_decides_the_workspace_of_a_shared_accountant(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    enter(db, tenant_b, who.user_id)
    async with signing_in(app_settings, fake_sms) as app:
        for tenant in (tenant_a, tenant_b):
            browser = await app.browser(tenant.ref)
            response = await browser.login(who)
            assert response.json()["session"]["tenant_id"] == str(tenant.id)
            tenants = (await browser.get("/me/tenants")).json()["data"]
            assert {t["id"] for t in tenants} == {str(tenant_a.id), str(tenant_b.id)}


async def test_an_unverified_claim_to_a_number_does_not_shadow_its_owner(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    owner, claimant = person(db, tenant_a), person(db, tenant_a)
    execute(
        db,
        "INSERT INTO core.user_login_identifier (user_id, kind, value) VALUES (%s, 'phone', %s)",
        claimant.user_id,
        owner.phone,
    )
    async with signing_in(app_settings, fake_sms) as app:
        response = await (await app.browser(tenant_a.ref)).login(owner)
    assert response.json()["session"]["user_id"] == str(owner.user_id)


async def test_login_works_while_the_workspace_is_read_only(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    set_status(db, tenant_a, TenantStatus.READ_ONLY)
    async with signing_in(app_settings, fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        assert (await browser.login(who)).status_code == 200
        assert (await browser.get("/me")).json()["tenant"]["status"] == "read_only"


# ---------------------------------------------------------------- عامل دوم


async def test_an_owner_needs_a_second_factor(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, fake_sms: FakeSms
) -> None:
    owner = person(db, tenant_a, owner=True)
    enter(db, tenant_b, owner.user_id)
    async with signing_in(app_settings, fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        first = (await browser.login(owner)).json()
        assert (first["status"], first["session"], first["mfa_methods"]) == ("mfa_required", None, ["otp_sms"])
        assert browser.token is None
        sent = await browser.post("/auth/otp/request", {"purpose": "mfa", "token": first["mfa_token"]})
        assert sent.status_code == 202, sent.text
        proof = {
            "mfa_token": first["mfa_token"],
            "method": "otp_sms",
            "challenge": sent.json()["challenge"],
            "code": await app.code_for(owner.phone),
        }
        elsewhere = await app.browser(tenant_b.ref)  # بلیت این میزبان در کسب‌وکار دیگر همان کاربر بی‌اثر است
        refused(await elsewhere.post("/auth/mfa/verify", proof))
        second = await browser.post("/auth/mfa/verify", proof)
        assert second.status_code == 200, second.text
        assert second.json()["session"]["mfa_pending"] is False
        assert (await browser.get("/me")).json()["session"]["mfa_at"] is not None
        replay = await (await app.browser(tenant_a.ref)).post("/auth/mfa/verify", proof)
        refused(replay)
    assert value(db, "SELECT amr FROM core.user_session WHERE user_id = %s", owner.user_id) == ["pwd", "otp_sms"]


async def test_a_second_factor_ticket_opens_one_session(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, keys: LocalKeyManager
) -> None:
    """همان بلیت با دو کد درست متفاوت، هم‌زمان: فقط یک نشست."""
    async with signing_in(app_settings, fake_sms, keys=lambda: keys) as app:
        mine = await enrol(app, tenant_a, person(db, tenant_a))
        before = value(db, "SELECT count(*) FROM core.user_session WHERE user_id = %s", mine.who.user_id)
        ticket = (await (await app.browser(tenant_a.ref)).login(mine.who)).json()["mfa_token"]
        proofs = [("recovery", mine.recovery_codes[0]), ("recovery", mine.recovery_codes[1]), ("totp", mine.code())]
        browsers = [await app.browser(tenant_a.ref) for _ in proofs]

        async def verify(n: int) -> int:
            method, code = proofs[n]
            body = {"mfa_token": ticket, "method": method, "code": code}
            return (await browsers[n].post("/auth/mfa/verify", body)).status_code

        assert sorted(await race(len(proofs), verify), key=str) == [200, 401, 401]
    assert value(db, "SELECT count(*) FROM core.user_session WHERE user_id = %s", mine.who.user_id) == before + 1


async def test_an_authenticator_code_works_once(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, keys: LocalKeyManager
) -> None:
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: keys) as app:
        mine = await enrol(app, tenant_a, person(db, tenant_a))
        stored = value(db, "SELECT totp_secret_enc FROM core.user_credential WHERE user_id = %s", mine.who.user_id)
        assert mine.secret not in stored
        assert base64.b32encode(mine.secret) not in stored
        browsers = [await app.browser(tenant_a.ref) for _ in range(5)]
        tickets = [(await b.login(mine.who)).json() for b in browsers]
        # کسی که رمزساز دارد با پیامک یا رمز دوباره از آن نمی‌گذرد (سرقت سیم‌کارت)
        assert {tuple(t["mfa_methods"]) for t in tickets} == {("totp", "recovery")}
        no_sms = {"purpose": "mfa", "token": tickets[0]["mfa_token"]}
        refused(await browsers[0].post("/auth/otp/request", no_sms))

        code = mine.code()

        async def verify(n: int) -> int:
            body = {"mfa_token": tickets[n]["mfa_token"], "method": "totp", "code": code}
            return (await browsers[n].post("/auth/mfa/verify", body)).status_code

        assert sorted(await race(4, verify), key=str) == [200, 401, 401, 401]
        older = {"mfa_token": tickets[4]["mfa_token"], "method": "totp", "code": mine.code(-1)}
        refused(await browsers[4].post("/auth/mfa/verify", older))  # گام کهنه‌تر از آخرین گام مصرف‌شده


async def test_a_recovery_code_works_once(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, keys: LocalKeyManager
) -> None:
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: keys) as app:
        mine = await enrol(app, tenant_a, person(db, tenant_a))
        assert len(set(mine.recovery_codes)) == 10
        written = mine.recovery_codes[0].upper().replace("-", " ")
        answers = []
        for _ in range(2):
            browser = await app.browser(tenant_a.ref)
            ticket = (await browser.login(mine.who)).json()["mfa_token"]
            body = {"mfa_token": ticket, "method": "recovery", "code": written}
            answers.append((await browser.post("/auth/mfa/verify", body)).status_code)
        assert answers == [200, 401]
        fresh = await mine.browser.post("/auth/recovery-codes")
        assert fresh.status_code == 200, fresh.text
        browser = await app.browser(tenant_a.ref)
        ticket = (await browser.login(mine.who)).json()["mfa_token"]
        old = {"mfa_token": ticket, "method": "recovery", "code": mine.recovery_codes[1]}
        refused(await browser.post("/auth/mfa/verify", old))
        new = old | {"code": fresh.json()["recovery_codes"][0]}
        assert (await browser.post("/auth/mfa/verify", new)).status_code == 200


async def test_guessing_the_second_factor_locks_the_account(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, keys: LocalKeyManager
) -> None:
    """مهاجمی که رمز را دارد با ورود تازه شمارندهٔ حدس‌های کد را صفر نمی‌کند."""
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: keys) as app:
        mine = await enrol(app, tenant_a, person(db, tenant_a))
        attacker = await app.browser(tenant_a.ref)
        tickets = [(await attacker.login(mine.who)).json()["mfa_token"] for _ in range(5)]
        for ticket in tickets:
            refused(await attacker.post("/auth/mfa/verify", {"mfa_token": ticket, "method": "totp", "code": "000000"}))
        refused(await attacker.login(mine.who))
        body = {"mfa_token": tickets[0], "method": "totp", "code": mine.code()}
        refused(await attacker.post("/auth/mfa/verify", body))


async def test_an_authenticator_needs_the_password_and_its_own_code(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms, keys: LocalKeyManager
) -> None:
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms, keys=lambda: keys) as app:
        browser = await app.browser(tenant_a.ref)
        await browser.login(who)
        await app.step_up(browser, who)
        refused(await browser.post("/auth/totp", {}))  # دزد یک نشست باز عامل خودش را ثبت نمی‌کند
        refused(await browser.post("/auth/totp", {"password": "wrong"}))
        early = await browser.post("/auth/totp/confirm", {"code": "123456"})
        assert early.json()["code"] == "core.identity.totp_not_active"
        assert (await browser.post("/auth/totp", {"password": who.password})).status_code == 200
        wrong = await browser.post("/auth/totp/confirm", {"code": "000000"})
        assert wrong.json()["code"] == "core.identity.totp_code_invalid"
        other = await app.browser(tenant_a.ref)
        assert (await other.login(who)).json()["status"] == "ok"  # تا تأیید، ورود عوض نشده است

        mine = await enrol(app, tenant_a, who)
        again = await mine.browser.post("/auth/totp", {"password": who.password})
        assert again.json()["code"] == "core.identity.totp_active"
        old = await other.call("DELETE", "/auth/totp")  # نشست بی عامل دوم آن را خاموش نمی‌کند
        assert old.json()["code"] == "core.auth.mfa_step_up_required"
        assert (await mine.browser.call("DELETE", "/auth/totp")).status_code == 204
        assert (await (await app.browser(tenant_a.ref)).login(who)).json()["status"] == "ok"
    assert value(db, "SELECT count(*) FROM core.user_recovery_code WHERE user_id = %s", who.user_id) == 0


async def test_an_account_without_any_second_factor_only_reaches_its_own_settings(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    fake_sms: FakeSms,
    keys: LocalKeyManager,
    allow_permissions: Callable[..., object],
) -> None:
    """مالکی که فقط نام کاربری و رمز دارد وارد می‌شود تا رمزساز ثبت کند، ولی کسب‌وکار تا آن وقت بسته است."""
    allow_permissions({"core.member.read"})
    owner = person(db, tenant_a, owner=True)
    name = f"owner-{uuid4().hex[:8]}"
    execute(db, "DELETE FROM core.user_login_identifier WHERE user_id = %s", owner.user_id)
    execute(
        db,
        "INSERT INTO core.user_login_identifier (user_id, kind, value, verified_at, is_primary)"
        " VALUES (%s, 'username', %s, now(), true)",
        owner.user_id,
        name,
    )
    async with signing_in(app_settings, fake_sms, keys=lambda: keys) as app:
        browser = await app.browser(tenant_a.ref)
        session = (await browser.post("/auth/login", {"login": name.upper(), "password": PASSWORD})).json()["session"]
        assert (session["mfa_pending"], session["mfa_methods"]) == (True, [])
        assert (await browser.get("/me")).json()["session"]["mfa_pending"] is True
        closed = await browser.get("/core/members")
        assert (closed.status_code, closed.json()["code"]) == (403, "core.auth.mfa_required")
        started = await browser.post("/auth/totp", {"password": PASSWORD})
        raw = totp_secret(started)
        confirmed = await browser.post("/auth/totp/confirm", {"code": totp_code(raw, int(time.time()) // 30)})
        assert confirmed.json()["session"]["mfa_pending"] is False
        assert (await browser.get("/core/members")).status_code == 200


# ---------------------------------------------------------------- تغییر و بازنشانی رمز


async def test_changing_the_password_ends_every_other_session(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        here, there = await app.browser(tenant_a.ref), await app.browser(tenant_a.ref)
        await here.login(who)
        await there.login(who)
        stolen = here.token
        refused(await here.post("/auth/password/change", {"old_password": "wrong", "new_password": NEW_PASSWORD}))
        refused(await here.post("/auth/password/change", {"new_password": NEW_PASSWORD}))
        for weak, problem in (
            ("short", "credential_too_short"),
            ("P@ssw0rd1404", "credential_common"),
            (f"{who.phone}ab", "credential_personal"),
            (PASSWORD, "credential_reused"),
        ):
            body = {"old_password": PASSWORD, "new_password": weak}
            answered = await here.post("/auth/password/change", body)
            assert answered.json()["code"] == f"core.identity.{problem}", weak
        changed = await here.post("/auth/password/change", {"old_password": PASSWORD, "new_password": NEW_PASSWORD})
        assert changed.status_code == 200, changed.text
        assert here.token not in {None, stolen}
        assert (await here.get("/me")).status_code == 200
        assert (await there.get("/me")).status_code == 401
        thief = await app.browser(tenant_a.ref)
        thief.cookies = {"__Host-hk_session": stolen or ""}
        assert (await thief.get("/me")).status_code == 401
        refused(await there.login(who))
        assert (await there.login(who, NEW_PASSWORD)).status_code == 200
    assert "password_changed" in events(db, who.user_id)


async def test_resetting_the_password_by_sms(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        signed_in, browser = await app.browser(tenant_a.ref), await app.browser(tenant_a.ref)
        await signed_in.login(who)
        ask = {"purpose": "password_reset", "phone": who.phone}
        challenge = (await browser.post("/auth/otp/request", ask)).json()["challenge"]
        code = await app.code_for(who.phone)
        body = {"challenge": challenge, "code": code, "new_password": "12345678901"}
        weak = await browser.post("/auth/password/reset", body)
        assert weak.json()["code"] == "core.identity.credential_common"  # کد نسوخته است
        body["new_password"] = NEW_PASSWORD
        refused(await browser.post("/auth/password/reset", body | {"code": "000000"}), "core.identity.otp_invalid")
        as_login = await browser.post("/auth/otp/verify", {"challenge": challenge, "code": code})
        refused(as_login, "core.identity.otp_invalid")  # کد بازنشانی رمز نشست نمی‌دهد
        done = await browser.post("/auth/password/reset", body)
        assert (done.status_code, browser.token) == (204, None)
        refused(await browser.post("/auth/password/reset", body), "core.identity.otp_invalid")
        assert (await signed_in.get("/me")).status_code == 401
        assert (await browser.login(who, NEW_PASSWORD)).status_code == 200
        # شمارهٔ ناشناخته همان پاسخ‌ها را می‌گیرد
        unknown = await browser.post("/auth/otp/request", ask | {"phone": fake_mobile()})
        assert (unknown.status_code, set(unknown.json())) == (202, {"challenge", "expires_in"})
        ghost = body | {"challenge": unknown.json()["challenge"]}
        refused(await browser.post("/auth/password/reset", ghost), "core.identity.otp_invalid")


async def test_a_temporary_password_must_be_replaced(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, fake_sms: FakeSms
) -> None:
    who = person(db, tenant_a)
    execute(db, "UPDATE core.user_credential SET must_change_password = true WHERE user_id = %s", who.user_id)
    async with signing_in(unlimited(app_settings), fake_sms) as app:
        browser = await app.browser(tenant_a.ref)
        first = (await browser.login(who)).json()
        assert (first["status"], first["session"]) == ("password_change_required", None)
        body = {"mfa_token": first["mfa_token"], "new_password": PASSWORD}
        same = await browser.post("/auth/password/reset", body)
        assert same.json()["code"] == "core.identity.credential_reused"
        body["new_password"] = NEW_PASSWORD
        answers = await race(2, lambda _: browser.post("/auth/password/reset", body))
        assert sorted(getattr(a, "status_code", 0) for a in answers) == [204, 422]
        assert (await browser.login(who, NEW_PASSWORD)).json()["status"] == "ok"
