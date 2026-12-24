"""زنجیرهٔ لبه روی برنامه و پایگاه دادهٔ واقعی: میزبان، گواهی، CSRF، نشانی کلاینت، محدودیت نرخ، سقف بدنه و نسخهٔ کلاینت."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from tests.support import tenants
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, SnapshotRouter, host_of, seed_for, serving
from tests.support.http_sample import DEPOSITS, KEY, PERMISSION, Sample, effects, sample_router
from tests.support.tenants import Member, SeedTenant

from hesabketab.kernel.context import Principal, TenantStatus
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.http import route
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.ratelimit import (
    PostgresRateLimiter,
    RateClass,
    RateKey,
    RateLimiterUnavailableError,
    RatePolicy,
    postgres,
)
from hesabketab.kernel.ratelimit.exact import decide_exact
from hesabketab.kernel.ratelimit.gcra import SECOND
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

BODY = {"amount": "10"}
PROFILE = "/api/v1/core/profile"
LOGIN = "/api/v1/auth/sample-login"


def code(response: httpx.Response) -> tuple[int, str]:
    assert response.headers["content-type"] == "application/problem+json", response.text
    return response.status_code, response.json()["code"]


async def deposit(api: httpx.AsyncClient, **headers: str) -> httpx.Response:
    return await api.post(DEPOSITS, json=BODY, headers={"Idempotency-Key": KEY} | headers)


# ---------------------------------------------------------------- میزبان و مستأجر


@pytest.mark.inv("INV-ARCH-14", "INV-API-12")
async def test_an_unknown_host_is_answered_from_the_snapshot(
    app_settings: Settings, sample: Sample, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """نه جست‌وجوی گواهی، نه اتصال پایگاه داده و نه تماس شبکه: فقط نمای محلی پرسیده می‌شود و سقف نرخ دارد."""
    snapshot = SnapshotRouter({host_of(tenant_a.ref): tenant_a.ref})
    http = HttpSettings(rate_limits={RateClass.UNKNOWN_HOST: ((3, 60),)})
    async with serving(app_settings, sample_router(sample), http=http, tenant_router=snapshot) as edge:
        api = await edge.anonymous()
        api.headers["Authorization"] = "Bearer " + edge.credentials.issue(seed_for(tenant_a.owner))
        monkeypatch.setattr(DbRouter, "primary", property(_refuse))
        monkeypatch.setattr(DbRouter, "dispatcher", property(_refuse))
        answers = [await api.get(PROFILE) for _ in range(4)]
        assert [code(a) for a in answers] == [(404, "core.tenant.not_found")] * 3 + [(429, "core.rate_limit.exceeded")]
        assert int(answers[-1].headers["retry-after"]) >= 1
        assert snapshot.asked == ["unknown.localhost"] * 4
        assert edge.credentials.presented == []
        # میزبان شناخته‌شده از همان نشانی هنوز پاسخ می‌گیرد
        known = await edge.client(tenant_a.owner)
        assert (await known.get(PROFILE)).status_code == 200


def _refuse(self: DbRouter) -> None:
    raise AssertionError("an unknown host must not reach the database")


@pytest.mark.inv("INV-API-12")
async def test_a_session_of_another_tenant_looks_like_an_unknown_host(
    edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    intruder = await edge.client(tenant_b.owner, host=tenant_a.ref)
    nowhere = await edge.client(tenant_b.owner)
    nowhere.base_url = httpx.URL("https://missing.localhost")
    refused, unknown = await deposit(intruder), await deposit(nowhere)
    assert code(refused) == (404, "core.tenant.not_found")
    volatile = {"request_id", "trace_id", "instance"}
    assert [{k: v for k, v in a.json().items() if k not in volatile} for a in (refused, unknown)] == [
        {k: v for k, v in refused.json().items() if k not in volatile}
    ] * 2
    assert effects(db, tenant_a) == effects(db, tenant_b) == 0


async def test_a_user_who_left_the_tenant_sees_only_himself(edge: EdgeUnderTest, tenant_a: SeedTenant) -> None:
    former = await edge.client(tenant_a.owner, tenant_id=None)
    assert (await former.get(PROFILE)).json()["tenant"] is None
    assert code(await deposit(former)) == (404, "core.tenant.not_found")


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (TenantStatus.PROVISIONING, (503, "core.tenant.provisioning")),
        (TenantStatus.ARCHIVED, (410, "core.tenant.archived")),
    ],
)
async def test_a_tenant_that_does_not_serve(
    app_settings: Settings, sample: Sample, tenant_a: SeedTenant, status: TenantStatus, expected: tuple[int, str]
) -> None:
    ref = type(tenant_a.ref)(tenant_a.ref.tenant_id, tenant_a.ref.slug, tenant_a.ref.cell_id, status)
    async with serving(app_settings, sample_router(sample), tenant_router=SnapshotRouter({host_of(ref): ref})) as edge:
        response = await (await edge.client(tenant_a.owner)).get(PROFILE)
        assert code(response) == expected
        assert response.headers.get("retry-after") == ("5" if expected[0] == 503 else None)
        assert (await (await edge.client(tenant_a.owner)).get("/api/v1/meta/client-compat")).status_code == 200


async def test_the_host_header_is_normalized(edge: EdgeUnderTest, tenant_a: SeedTenant) -> None:
    api = await edge.client(tenant_a.owner)
    for host in (f"{host_of(tenant_a.ref).upper()}:8443", f"{host_of(tenant_a.ref)}."):
        assert (await api.get(PROFILE, headers={"Host": host})).json()["tenant"] == tenant_a.ref.slug


# ---------------------------------------------------------------- گواهی و CSRF


async def test_a_missing_or_wrong_credential_is_401(edge: EdgeUnderTest, tenant_a: SeedTenant) -> None:
    api = await edge.client(tenant_a.owner)
    token = api.headers["authorization"]
    edge.credentials.revoke(token.removeprefix("Bearer "))
    anonymous = await edge.anonymous(tenant_a.ref)
    for caller in (api, anonymous):
        response = await deposit(caller)
        assert code(response) == (401, "core.auth.unauthenticated")
        assert response.headers["www-authenticate"] == "Bearer"
    for bad in ("Basic YTpi", "Bearer", "Bearer a b", "Bearer " + "x" * 513):
        assert (await anonymous.get(PROFILE, headers={"Authorization": bad})).status_code == 401


async def test_the_resolver_sees_the_credential_as_sent(edge: EdgeUnderTest, tenant_a: SeedTenant) -> None:
    api = await edge.client(tenant_a.owner)
    await api.get(PROFILE, headers={"X-Forwarded-For": "203.0.113.9", "User-Agent": "probe/1"})
    (seen,) = edge.credentials.presented
    assert (seen.kind, seen.tenant, seen.ip, seen.user_agent) == ("bearer", tenant_a.ref, "203.0.113.9", "probe/1")
    assert seen.secret not in repr(seen)


async def test_a_member_without_the_permission_is_403(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, allow_permissions: Callable[..., Any]
) -> None:
    allow_permissions({"core.member.read"})
    assert code(await deposit(api)) == (403, "core.auth.forbidden")
    assert effects(db, tenant_a) == 0


@pytest.mark.inv("INV-SEC-05")
async def test_a_browser_needs_the_csrf_header_on_unsafe_methods(
    edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant
) -> None:
    browser = await edge.browser(tenant_a.owner)
    assert (await browser.get(PROFILE)).status_code == 200  # خواندن بی سرآیند
    headers: list[dict[bytes, bytes]] = [{}, *({b"X-HK-CSRF": v} for v in (b"", b"other", b"csrf-token\xe9"))]
    for wrong in headers:
        response = await browser.post(DEPOSITS, json=BODY, headers={b"Idempotency-Key": KEY.encode()} | wrong)
        assert code(response) == (403, "core.auth.csrf_failed")
        assert (await browser.request("DELETE", f"{DEPOSITS}/{uuid4()}", headers=wrong)).status_code == 403
    assert effects(db, tenant_a) == 0
    assert (await deposit(browser, **{"X-HK-CSRF": "csrf-token"})).status_code == 201


@pytest.mark.inv("INV-SEC-05")
async def test_a_session_cookie_without_a_csrf_cookie_changes_nothing(
    edge: EdgeUnderTest, tenant_a: SeedTenant
) -> None:
    browser = await edge.browser(tenant_a.owner)
    browser.headers["Cookie"] = browser.headers["cookie"].split(";")[0]
    assert code(await deposit(browser, **{"X-HK-CSRF": ""})) == (403, "core.auth.csrf_failed")


async def test_login_works_with_a_stale_cookie(edge: EdgeUnderTest, tenant_a: SeedTenant) -> None:
    browser = await edge.browser(tenant_a.owner)
    browser.headers["Cookie"] = "__Host-hk_session=expired"
    assert (await browser.post(LOGIN)).json() == {"ok": True}


# ---------------------------------------------------------------- نشانی کلاینت


async def _ip(edge: EdgeUnderTest, member: Member, peer: str, *forwarded: str) -> str | None:
    api = await edge.client(member)
    transport = httpx.ASGITransport(app=edge.app, client=(peer, 40000))
    headers = [("authorization", api.headers["authorization"]), *(("x-forwarded-for", f) for f in forwarded)]
    async with httpx.AsyncClient(transport=transport, base_url=api.base_url, headers=headers) as direct:
        return (await direct.get(PROFILE)).json()["ip"]  # type: ignore[no-any-return]


async def test_a_forged_forwarded_address_is_ignored(edge: EdgeUnderTest, tenant_a: SeedTenant) -> None:
    member = tenant_a.owner
    assert await _ip(edge, member, "198.51.100.7", "10.0.0.1") == "198.51.100.7"  # بی پراکسی ما
    assert await _ip(edge, member, "127.0.0.1", "10.0.0.1, 198.51.100.7") == "198.51.100.7"
    assert await _ip(edge, member, "127.0.0.1", "10.0.0.1", "198.51.100.7") == "198.51.100.7"
    assert await _ip(edge, member, "127.0.0.1", "127.0.0.9, 127.0.0.2") == "127.0.0.9"
    assert await _ip(edge, member, "127.0.0.1") == "127.0.0.1"


# ---------------------------------------------------------------- محدودیت نرخ


@pytest.fixture
async def strict(app_settings: Settings, sample: Sample) -> AsyncIterator[EdgeUnderTest]:
    limits = {
        RateClass.READ: ((3, 60),),
        RateClass.BULK: ((2, 60),),
        RateClass.PUBLIC_API: ((2, 60),),
        RateClass.AUTH_LOGIN: ((4, 60), (6, 300)),
    }
    async with serving(app_settings, sample_router(sample), http=HttpSettings(rate_limits=limits)) as edge:
        yield edge


async def test_the_limit_is_per_user_and_says_when_to_return(
    strict: EdgeUnderTest, db: Database, tenant_a: SeedTenant
) -> None:
    api = await strict.client(tenant_a.owner)
    answers = [await api.get(PROFILE) for _ in range(4)]
    assert [a.status_code for a in answers] == [200, 200, 200, 429]
    assert [a.headers["ratelimit"].split(";")[1] for a in answers] == ["r=2", "r=1", "r=0", "r=0"]
    assert {a.headers["ratelimit-policy"] for a in answers} == {'"read";q=3;w=60'}
    refused = answers[-1]
    assert (code(refused), refused.json()["retryable"]) == ((429, "core.rate_limit.exceeded"), True)
    assert 1 <= int(refused.headers["retry-after"]) <= 20
    colleague = await strict.client(tenants.add_member(db, tenant_a, "colleague"))
    assert (await colleague.get(PROFILE)).status_code == 200


async def test_bulk_is_counted_for_the_whole_tenant(
    strict: EdgeUnderTest, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    callers = [tenant_a.owner, tenants.add_member(db, tenant_a, "colleague"), tenant_a.owner, tenant_b.owner]
    items = {"items": [{"ref": "a", "op": "create", "data": BODY}]}
    statuses = []
    for i, member in enumerate(callers):
        api = await strict.client(member)
        response = await api.post(f"{DEPOSITS}/bulk", json=items, headers={"Idempotency-Key": f"{KEY}-{i}"})
        statuses.append(response.status_code)
    assert statuses == [200, 200, 429, 200]


async def test_a_member_without_the_permission_does_not_spend_the_quota_of_the_shop(
    strict: EdgeUnderTest, db: Database, tenant_a: SeedTenant, allow_permissions: Callable[..., Any]
) -> None:
    items = {"items": [{"ref": "a", "op": "create", "data": BODY}]}

    async def bulk(member: Member, number: int) -> int:
        api = await strict.client(member)
        response = await api.post(f"{DEPOSITS}/bulk", json=items, headers={"Idempotency-Key": f"{KEY}-{number}"})
        return response.status_code

    allow_permissions({"core.member.read"})
    outsiders = [tenants.add_member(db, tenant_a, f"outsider-{n}") for n in range(2)]
    assert [await bulk(member, n) for n, member in enumerate(outsiders * 3)] == [403, 403, 403, 403, 429, 429]
    allow_permissions({PERMISSION})
    assert [await bulk(tenant_a.owner, 10 + n) for n in range(3)] == [200, 200, 429]


async def test_an_api_key_has_its_own_ceiling(strict: EdgeUnderTest, tenant_a: SeedTenant) -> None:
    key = Principal(kind="service", user_id=uuid4(), api_key_id=uuid4())
    api = await strict.client(tenant_a.owner, principal=key)
    answers = [await api.get(PROFILE) for _ in range(3)]
    assert [a.status_code for a in answers] == [200, 200, 429]
    # کلاینت همیشه تنگ‌ترین سقف را می‌بیند، نه آخرین سقف سنجیده‌شده را
    assert [a.headers["ratelimit"].split(";")[:2] for a in answers] == [
        ['"public_api"', r] for r in ("r=1", "r=0", "r=0")
    ]


async def test_login_is_counted_in_postgresql_without_valkey(
    strict: EdgeUnderTest, db: Database, tenant_a: SeedTenant
) -> None:
    api = await strict.anonymous(tenant_a.ref)
    # مشترک IPv6 هر بار نشانی دیگری از /64 خودش را به کار می‌برد
    answers = [await api.post(LOGIN, headers={"X-Forwarded-For": f"2001:db8:0:7::{uuid4().hex[:4]}"}) for _ in range(5)]
    assert [a.status_code for a in answers] == [200] * 4 + [429]
    assert answers[0].headers["ratelimit-policy"] == '"auth.login";q=4;w=60, "auth.login";q=6;w=300'
    assert (await api.post(LOGIN, headers={"X-Forwarded-For": f"2001:db8:1::{uuid4().hex[:4]}"})).status_code == 200
    with db.admin() as conn:
        keys = conn.execute("SELECT bucket_key FROM core.rate_limit_counter").fetchall()
    assert keys
    assert not [k for (k,) in keys if "2001:" in str(k)]  # نشانی خوانا ذخیره نمی‌شود؛ چهار رقم تنها در hash هم پیش می‌آید


async def test_login_stays_closed_when_nothing_can_count(
    strict: EdgeUnderTest, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(self: PostgresRateLimiter, key: RateKey, policy: RatePolicy) -> Any:
        raise RateLimiterUnavailableError("down")

    monkeypatch.setattr(PostgresRateLimiter, "hit", broken)
    api = await strict.client(tenant_a.owner)
    refused = await api.post(LOGIN)
    assert (code(refused)[0], refused.headers["retry-after"]) == (503, "5")
    assert (await api.get(PROFILE)).status_code == 200  # کلاس‌های دیگر باز می‌مانند


async def test_the_postgresql_counter_is_exact_under_a_race(db_router: DbRouter) -> None:
    limiter = PostgresRateLimiter(lambda: db_router.primary)
    key, policy = RateKey(RateClass.AUTH_LOGIN_NAME, f"race-{uuid4()}"), RatePolicy(10, 86_400)
    decisions = await race(40, lambda _: limiter.hit(key, policy))
    assert not [d for d in decisions if isinstance(d, Exception)]
    allowed = [d for d in decisions if not isinstance(d, Exception) and d.allowed]
    assert sorted(d.remaining for d in allowed) == list(range(10))


async def test_the_sql_and_the_python_code_give_the_same_answer(db_router: DbRouter) -> None:
    """همان محاسبهٔ `exact.decide_exact` با ساعت آزمون؛ بقیهٔ دستور همان است که در تولید اجرا می‌شود."""
    assert postgres._HIT.text.count("clock_timestamp()") == 1
    timed = text(postgres._HIT.text.replace("clock_timestamp()", "CAST(:at AS timestamptz)"))
    epoch = datetime(2026, 3, 21, tzinfo=UTC)
    async with db_router.primary.connect() as conn:
        for quota, window in ((1, 1), (1, 60), (3, 10), (5, 300), (10, 900)):
            policy, key, now = RatePolicy(quota, window), f"auth_login:{uuid4().hex * 2}", 0
            live: tuple[int, ...] = ()
            for step in range(80):
                # فاصله‌های تکرارپذیر: هم‌زمان یا یک میکروثانیه بعد، به آهنگ سهم، کمتر از یک پنجره، و درست یک پنجره
                draw = int.from_bytes(sha256(f"{quota}/{window}/{step}".encode()).digest()[:8])
                whole = window * SECOND
                now += ((draw >> 2) % 2, (draw >> 2) % (whole // quota), (draw >> 2) % whole, whole)[draw % 4]
                live, expected = decide_exact(live, now, policy)
                params = {"key": key, "window": window, "quota": quota, "at": epoch + timedelta(microseconds=now)}
                assert postgres._decision((await conn.execute(timed, params)).one(), policy) == expected
            stored = await conn.scalar(
                text("SELECT sum(hits) FROM core.rate_limit_counter WHERE bucket_key = :key"), {"key": key}
            )
            assert stored == len(live)  # ردیف بیرون از پنجره پاک شده است
        await conn.rollback()


async def test_the_postgresql_quota_comes_back_after_retry_after(db_router: DbRouter) -> None:
    limiter = PostgresRateLimiter(lambda: db_router.primary)
    key, policy = RateKey(RateClass.AUTH_OTP_SEND, f"slide-{uuid4()}"), RatePolicy(1, 1)
    assert (await limiter.hit(key, policy)).allowed
    refused = await limiter.hit(key, policy)
    assert (refused.allowed, refused.retry_after_s) == (False, 1)
    await asyncio.sleep(refused.retry_after_s)
    assert (await limiter.hit(key, policy)).allowed


# ---------------------------------------------------------------- سقف بدنه و نسخه


async def test_a_body_without_a_length_is_counted(api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant) -> None:
    sent = 0

    async def endless() -> AsyncIterator[bytes]:
        nonlocal sent
        yield b'{"amount": "1", "note": "'
        for _ in range(4096):
            sent += 65_536
            yield b"x" * 65_536

    headers = {"Idempotency-Key": KEY, "Content-Type": "application/json"}
    response = await api.post(DEPOSITS, content=endless(), headers=headers)
    assert code(response) == (413, "core.request.too_large")
    assert sent <= 2 * 1024 * 1024 + 65_536  # خواندن همان‌جا می‌ایستد
    big = await api.post(DEPOSITS, content=b"x" * (2 * 1024 * 1024 + 1), headers=headers)
    assert code(big) == (413, "core.request.too_large")
    assert effects(db, tenant_a) == 0


async def test_the_media_type_must_be_json(api: httpx.AsyncClient) -> None:
    response = await api.post(
        DEPOSITS, content="amount=1", headers={"Idempotency-Key": KEY, "Content-Type": "text/plain"}
    )
    assert code(response) == (415, "core.request.unsupported_media_type")


async def test_old_clients_are_asked_to_upgrade(app_settings: Settings, sample: Sample, tenant_a: SeedTenant) -> None:
    http = HttpSettings(min_client_versions={"web": "2027.1", "pos/psp-sep": "2027.3.1"})
    async with serving(app_settings, sample_router(sample), http=http) as edge:
        api = await edge.client(tenant_a.owner)
        cases = {
            "web/2026.12.1": 426,
            "web/2027.1.0": 200,
            "pos/2026.1 (android; psp-sep)": 426,
            "pos/2026.1 (android; psp-pna)": 200,
            "pos/2027.3.1-beta.2 (android; psp-sep)": 200,
            "other/0.1": 200,
            "rubbish": 200,
        }
        for client, status in cases.items():
            response = await api.get(PROFILE, headers={"X-HK-Client": client})
            assert response.status_code == status, client
        old = await api.get(PROFILE, headers={"X-HK-Client": "web/1"})
        assert code(old) == (426, "core.client.upgrade_required")
        assert old.json()["params"] == {"minimum_version": "2027.1"}


async def test_every_answer_carries_the_security_headers(edge: EdgeUnderTest, tenant_a: SeedTenant) -> None:
    api, unknown = await edge.client(tenant_a.owner), await edge.anonymous()
    for response in (await api.get(PROFILE), await api.get("/api/v1/nothing"), await unknown.get(PROFILE)):
        assert response.headers["content-security-policy"].startswith("default-src 'none'; frame-ancestors 'none'")
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["referrer-policy"] == "no-referrer"
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-request-id"]


async def test_a_report_says_how_fresh_it_is(api: httpx.AsyncClient) -> None:
    response = await api.get("/api/v1/core/totals", params={"year": 1405})
    assert response.json() == {"year": 1405}
    assert response.headers["x-hk-data-as-of"].endswith("Z")
    assert response.headers["ratelimit"].startswith('"report"')


async def test_a_replica_that_has_replayed_nothing_has_no_time(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pg_last_xact_replay_timestamp()` روی نسخهٔ خواندنی تازه NULL است؛ گزارش نباید برای یک سرآیند ۵۰۰ شود."""
    monkeypatch.setattr(route, "_AS_OF", text("SELECT CAST(NULL AS timestamptz)"))
    response = await api.get("/api/v1/core/totals", params={"year": 1405})
    assert (response.status_code, "x-hk-data-as-of" in response.headers) == (200, False)
