"""idempotency با PostgreSQL، نقش `hk_app` و درخواست‌های هم‌زمان واقعی.

INV-IDEM-01..03، INV-API-02، INV-API-03، INV-SEC-07.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections import Counter
from collections.abc import Callable
from typing import Any

import httpx
import psycopg
import pytest
from psycopg.conninfo import make_conninfo
from sqlalchemy import text
from starlette.responses import JSONResponse
from starlette.types import Message
from tests.support import tenants
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, host_of, serving
from tests.support.http_sample import DEPOSITS, KEY, Sample, effects, sample_router
from tests.support.tenants import Member, SeedTenant

from hesabketab.kernel.context import Principal, TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http import idempotency, route
from hesabketab.kernel.http.errors import ProblemError
from hesabketab.kernel.http.idempotency import BusyIdempotencyKeyError, IdempotentRequest, run_idempotent
from hesabketab.kernel.settings import SecretRef, Settings

pytestmark = pytest.mark.db

PGBOUNCER_DSN = os.environ.get("HK_TEST_PGBOUNCER_DSN", "")
RACERS = 40
BODY = {"amount": "1500000", "note": "واریز"}


async def deposit(api: httpx.AsyncClient, key: str | None = KEY, body: Any = BODY, **options: Any) -> httpx.Response:
    headers = {"Idempotency-Key": key} if key is not None else {}
    return await api.post(DEPOSITS, json=body, headers=headers, **options)


def stored(db: Database, tenant: SeedTenant) -> list[tuple[Any, ...]]:
    with db.admin() as conn:
        return conn.execute(
            "SELECT idem_key, response_status, response_body, response_headers, resource_type, resource_id,"
            " extract(epoch FROM expires_at - created_at)::int FROM core.idempotency_key WHERE tenant_id = %s"
            " ORDER BY created_at",
            [tenant.id],
        ).fetchall()


def code(response: httpx.Response) -> tuple[int, str | None]:
    return response.status_code, response.json().get("code")


# ---------------------------------------------------------------- بازپخش


@pytest.mark.inv("INV-IDEM-02", "INV-API-02")
async def test_a_retry_replays_the_stored_response(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, sample: Sample
) -> None:
    first, second = await deposit(api), await deposit(api)
    assert (first.status_code, second.status_code) == (201, 201)
    assert second.json() == first.json()
    assert "idempotent-replayed" not in first.headers
    assert second.headers["idempotent-replayed"] == "true"
    # فقط etag و location ذخیره می‌شوند
    assert [second.headers.get(n) for n in ("etag", "location")] == ['"1"', first.headers["location"]]
    assert (first.headers["x-not-stored"], second.headers.get("x-not-stored")) == ("x", None)
    assert (sample.calls, effects(db, tenant_a)) == (1, 1)
    ((key, status, body, headers, kind, resource_id, ttl),) = stored(db, tenant_a)
    assert (key, status, kind, ttl) == (KEY, 201, "core.deposit", 86400)
    assert (body["id"], str(resource_id)) == (first.json()["id"], first.json()["id"])
    assert set(headers) == {"etag", "location"}


async def test_an_answer_without_a_body_is_replayed_too(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    path, headers = f"{DEPOSITS}/{tenant_a.company_id}", {"Idempotency-Key": KEY, "If-Match": '"1"'}
    first, second = await api.delete(path, headers=headers), await api.delete(path, headers=headers)
    assert (first.status_code, first.content) == (second.status_code, second.content) == (204, b"")
    assert second.headers["idempotent-replayed"] == "true"
    assert effects(db, tenant_a) == 1


async def test_formatting_of_the_body_does_not_matter(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    await deposit(api)
    text_ = '{ "note" : "\\u0648\\u0627\\u0631\\u06cc\\u0632",\n "amount":"1500000" }'
    again = await api.post(
        DEPOSITS, content=text_, headers={"Idempotency-Key": KEY, "Content-Type": "application/json; charset=utf-8"}
    )
    assert again.headers["idempotent-replayed"] == "true"
    assert effects(db, tenant_a) == 1


@pytest.mark.parametrize("change", ["value", "default", "missing", "route", "method"])
@pytest.mark.inv("INV-IDEM-02", "INV-API-02")
async def test_a_key_is_not_reused_for_another_request(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, change: str
) -> None:
    await deposit(api)
    headers = {"Idempotency-Key": KEY, "If-Match": '"1"'}
    other = f"{DEPOSITS}/{tenant_a.company_id}"
    requests: dict[str, Callable[[], Any]] = {
        "value": lambda: deposit(api, body=BODY | {"amount": "1500001"}),
        # مقدار پیش‌فرض صریح هم بدنهٔ دیگری است: hash پیش از Pydantic گرفته می‌شود
        "default": lambda: deposit(api, body=BODY | {"tags": []}),
        "missing": lambda: deposit(api, body={"amount": "1500000"}),
        "route": lambda: api.patch(other, json=BODY, headers=headers),
        "method": lambda: api.delete(other, headers=headers),
    }
    assert code(await requests[change]()) == (422, "core.idempotency.key_reused")
    assert effects(db, tenant_a) == 1


async def test_path_parameters_are_part_of_the_request(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    headers = {"Idempotency-Key": KEY, "If-Match": '"1"'}
    await api.delete(f"{DEPOSITS}/{tenant_a.company_id}", headers=headers)
    assert code(await api.delete(f"{DEPOSITS}/{tenant_a.branch_id}", headers=headers)) == (
        422,
        "core.idempotency.key_reused",
    )


@pytest.mark.inv("INV-IDEM-01")
async def test_a_key_belongs_to_one_principal(
    edge: EdgeUnderTest, api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    colleague = await edge.client(tenants.add_member(db, tenant_a, "colleague"))
    stranger = await edge.client(tenant_b.owner)
    answers = [await deposit(caller, body=BODY) for caller in (api, colleague, stranger)]
    assert [a.status_code for a in answers] == [201] * 3
    assert len({a.json()["id"] for a in answers}) == 3
    assert (effects(db, tenant_a), effects(db, tenant_b)) == (2, 1)


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        (None, (428, "core.idempotency.key_required")),
        ("short", (400, "core.idempotency.key_invalid")),
        ("k" * 256, (400, "core.idempotency.key_invalid")),
        ("key with spaces 123", (400, "core.idempotency.key_invalid")),
    ],
)
async def test_the_key_is_checked_before_anything_else(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, key: str | None, expected: tuple[int, str]
) -> None:
    assert code(await deposit(api, key, body={"amount": "wrong"})) == expected
    assert effects(db, tenant_a) == 0


async def test_optional_keys_are_honoured(api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant) -> None:
    path = f"{DEPOSITS}/{tenant_a.company_id}"
    for headers in ({}, {}, {"Idempotency-Key": KEY}, {"Idempotency-Key": KEY}):
        answer = await api.patch(path, json=BODY, headers={"If-Match": '"3"'} | headers)
        assert (answer.status_code, answer.headers["etag"]) == (200, '"4"')
    assert effects(db, tenant_a) == 3


# ---------------------------------------------------------------- بدنه‌ای که hash نمی‌شود


@pytest.mark.parametrize(
    ("content", "expected", "pointer"),
    [
        (b"{", (400, "core.request.invalid"), None),
        (b"\xff\xfe", (400, "core.request.invalid"), None),
        (b'{"amount": NaN}', (422, "core.validation.failed"), "/amount"),
        (b"[" * 100_000, (400, "core.request.invalid"), None),
        (b"[" * 200 + b"]" * 200, (422, "core.validation.failed"), ""),
        (b'{"amount": "1", "note": "\\ud800"}', (422, "core.validation.failed"), "/note"),
        (b'{"amount": 10.5}', (422, "core.validation.failed"), "/amount"),
        (b'{"amount": 1e400}', (422, "core.validation.failed"), "/amount"),
        (b'{"amount": 9007199254740993}', (422, "core.validation.failed"), "/amount"),
        (b'{"amount": ' + b"9" * 5000 + b"}", (400, "core.request.invalid"), None),
        (b"null", (422, "core.validation.failed"), ""),
    ],
    ids=["cut", "bytes", "nan", "very_deep", "deep", "surrogate", "float", "huge_float", "2**53+1", "digits", "null"],
)
async def test_a_body_that_cannot_be_hashed_is_a_client_error(
    api: httpx.AsyncClient,
    db: Database,
    tenant_a: SeedTenant,
    content: bytes,
    expected: tuple[int, str],
    pointer: str | None,
) -> None:
    headers = {"Idempotency-Key": KEY, "Content-Type": "application/json"}
    response = await api.post(DEPOSITS, content=content, headers=headers)
    assert code(response) == expected
    assert [e["pointer"] for e in response.json().get("errors", [])] == ([pointer] if pointer is not None else [])
    assert stored(db, tenant_a) == []
    assert (await deposit(api)).status_code == 201  # کلید سوخته نشده است


# ---------------------------------------------------------------- هم‌زمانی


@pytest.fixture
def turned_away(monkeypatch: pytest.MonkeyPatch) -> Counter[asyncio.Task[Any] | None]:
    """درخواست‌هایی که کلید را در دست دیگری دیده‌اند و شمار دفعه‌های هرکدام: نشان رقابت واقعی، نه پشت سر هم."""
    seen: Counter[asyncio.Task[Any] | None] = Counter()

    async def watched(uow: UnitOfWork, req: IdempotentRequest, handler: Callable[[], Any]) -> Any:
        try:
            return await run_idempotent(uow, req, handler)
        except BusyIdempotencyKeyError:
            seen[asyncio.current_task()] += 1
            raise

    monkeypatch.setattr(route, "run_idempotent", watched)
    return seen


def _summary(answers: list[httpx.Response | Exception]) -> Counter[tuple[int, str | None, bool]]:
    summary: Counter[tuple[int, str | None, bool]] = Counter()
    for answer in answers:
        assert isinstance(answer, httpx.Response), answer
        summary[(*code(answer), answer.headers.get("idempotent-replayed") == "true")] += 1
    return summary


@pytest.mark.serial  # تا ۸۰ اتصال هم‌زمان؛ سقف پیش‌فرض خوشه ۱۰۰ است
@pytest.mark.inv("INV-IDEM-02", "INV-API-02")
async def test_forty_identical_requests_have_one_effect(
    app_settings: Settings, db: Database, tenant_a: SeedTenant, sample: Sample, turned_away: Counter[Any]
) -> None:
    await _race_one_key(app_settings, db, tenant_a, sample, turned_away)


@pytest.mark.serial
@pytest.mark.pgbouncer
@pytest.mark.skipif(not PGBOUNCER_DSN, reason="HK_TEST_PGBOUNCER_DSN not set (PgBouncer transaction mode)")
@pytest.mark.inv("INV-IDEM-02", "INV-API-02")
async def test_forty_identical_requests_through_pgbouncer(
    app_settings: Settings,
    db: Database,
    tenant_a: SeedTenant,
    sample: Sample,
    turned_away: Counter[Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HK_T_BOUNCER_DSN", make_conninfo(PGBOUNCER_DSN, dbname=db.name))
    databases = app_settings.db
    assert databases is not None
    pooled = databases.model_copy(update={"url_primary": SecretRef.parse("env://HK_T_BOUNCER_DSN")})
    await _race_one_key(app_settings.model_copy(update={"db": pooled}), db, tenant_a, sample, turned_away)


async def _race_one_key(
    settings: Settings, db: Database, tenant: SeedTenant, sample: Sample, turned_away: Counter[Any]
) -> None:
    """۴۰ درخواست هم‌زمان با ۴۰ اتصال: یکی کار را می‌کند، بقیه کلید را در دست او می‌بینند و پاسخ همان را می‌گیرند."""

    async def crowd(uow: UnitOfWork) -> None:
        for _ in range(100):  # تا همه به کلید برسند
            if len(turned_away) >= RACERS - 1:
                return
            await asyncio.sleep(0.05)

    sample.before_reply = crowd
    assert settings.db is not None
    wide = settings.model_copy(update={"db": settings.db.model_copy(update={"pool_size": RACERS, "max_overflow": 0})})
    async with serving(wide, sample_router(sample)) as edge:
        api = await edge.client(tenant.owner)
        answers = await race(RACERS, lambda _: deposit(api))
    assert _summary(answers) == {(201, None, False): 1, (201, None, True): RACERS - 1}
    assert len({a.json()["id"] for a in answers if isinstance(a, httpx.Response)}) == 1
    assert len(turned_away) == RACERS - 1
    assert (sample.calls, effects(db, tenant), len(stored(db, tenant))) == (1, 1, 1)


@pytest.mark.inv("INV-IDEM-02", "INV-API-02")
async def test_duplicates_of_a_slow_request_take_nobody_elses_connection(
    app_settings: Settings, tenant_a: SeedTenant, tenant_b: SeedTenant, sample: Sample, turned_away: Counter[Any]
) -> None:
    """۶۰ تکرار یک درخواست کند با استخر سه‌تایی: مستأجر دیگر پاسخ می‌گیرد و فرایند آماده می‌ماند.

    سنجه شمار پرسش‌های منتظران از پایگاه داده است، نه ساعت: ۵۹ منتظر روی هم به اندازهٔ یک نفر می‌پرسند. زمان پاسخ همسایه به
    سرعت ماشین بند است و روی ماشین کند همین آزمون را گاهی می‌شکست؛ همسایه‌ای که اتصال نگیرد پس از ۵ ثانیه ۵۰۳ می‌گیرد.
    """
    release, entered = asyncio.Event(), asyncio.Event()

    async def hold(uow: UnitOfWork) -> None:
        if uow.ctx.tenant is not None and uow.ctx.tenant.tenant_id == tenant_a.id:
            entered.set()
            await release.wait()

    sample.before_reply = hold
    assert app_settings.db is not None
    small = app_settings.model_copy(update={"db": app_settings.db.model_copy(update={"pool_size": 3})})
    async with serving(small, sample_router(sample)) as edge:
        api, neighbour = await edge.client(tenant_a.owner), await edge.client(tenant_b.owner)
        crowd = [asyncio.create_task(deposit(api)) for _ in range(60)]
        await entered.wait()
        while len(turned_away) < 59:  # noqa: ASYNC110 — شمارندهٔ آزمون رویداد ندارد
            await asyncio.sleep(0.02)
        started, before = time.monotonic(), turned_away.total()
        for number in range(10):
            assert (await deposit(neighbour, f"neighbour-key-{number:04}")).status_code == 201
        assert (await neighbour.get("/readyz")).status_code == 200
        await asyncio.sleep(max(0.0, started + 1 - time.monotonic()))
        # یک نفر با مکث ۲۵ تا ۵۰۰ میلی‌ثانیه: هفت پرسش در آغاز و سپس حداکثر چهار پرسش در ثانیه
        assert 1 <= turned_away.total() - before <= 8 + 4 * (time.monotonic() - started)
        release.set()
        assert _summary(await asyncio.gather(*crowd)) == {(201, None, False): 1, (201, None, True): 59}


async def test_a_full_pool_does_not_make_the_process_unready(
    app_settings: Settings, tenant_a: SeedTenant, sample: Sample
) -> None:
    release = asyncio.Event()

    async def hold(uow: UnitOfWork) -> None:
        await release.wait()

    sample.before_reply = hold
    assert app_settings.db is not None
    small = app_settings.model_copy(update={"db": app_settings.db.model_copy(update={"pool_size": 2})})
    async with serving(small, sample_router(sample)) as edge:
        api = await edge.client(tenant_a.owner)
        busy = [asyncio.create_task(deposit(api, f"busy-key-{n:010}")) for n in range(2)]
        while sample.calls < 2:  # noqa: ASYNC110 — شمارندهٔ آزمون رویداد ندارد
            await asyncio.sleep(0.02)
        assert (await api.get("/readyz")).status_code == 200
        release.set()
        assert [a.status_code for a in await asyncio.gather(*busy)] == [201, 201]


@pytest.mark.serial
@pytest.mark.inv("INV-IDEM-02", "INV-API-02")
async def test_a_busy_key_is_refused_and_replayed_later(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, sample: Sample
) -> None:
    """درخواست دوم ۱۰ ثانیهٔ سند پشت اولی می‌ماند: ۴۰۹ با `Retry-After: 2`، و تکرار بعدی پاسخ همان را می‌گیرد."""
    release = asyncio.Event()
    entered = asyncio.Event()

    async def hold(uow: UnitOfWork) -> None:
        entered.set()
        await release.wait()

    sample.before_reply = hold
    first = asyncio.create_task(deposit(api))
    await entered.wait()
    started = time.monotonic()
    busy = await deposit(api)
    assert 9 < time.monotonic() - started < 12
    assert code(busy) == (409, "core.idempotency.in_progress")
    assert (busy.headers["retry-after"], busy.json()["retryable"]) == ("2", True)
    release.set()
    assert (await first).status_code == 201
    later = await deposit(api)
    assert (later.status_code, later.headers["idempotent-replayed"]) == (201, "true")
    assert (sample.calls, effects(db, tenant_a)) == (1, 1)


@pytest.mark.inv("INV-API-03")
async def test_the_waiting_request_does_the_work_when_the_first_fails(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, sample: Sample, turned_away: Counter[Any]
) -> None:
    entered = asyncio.Event()

    async def fail_once(uow: UnitOfWork) -> None:
        if sample.calls > 1:
            return
        entered.set()
        while not turned_away:  # noqa: ASYNC110 — شمارندهٔ آزمون رویداد ندارد
            await asyncio.sleep(0.02)
        raise RuntimeError("the first request dies after its writes")

    sample.before_reply = fail_once
    first = asyncio.create_task(deposit(api))
    await entered.wait()
    second = await deposit(api)
    assert code(await first) == (500, "core.internal.unexpected")
    assert (second.status_code, second.headers.get("idempotent-replayed")) == (201, None)
    assert (sample.calls, effects(db, tenant_a), len(stored(db, tenant_a))) == (2, 1, 1)


# ---------------------------------------------------------------- کلید و اثر در یک تراکنش


@pytest.mark.inv("INV-IDEM-01", "INV-API-03")
async def test_an_error_leaves_neither_key_nor_effect(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, sample: Sample
) -> None:
    async def fail(uow: UnitOfWork) -> None:
        await uow.session.execute(text("SELECT 1 / 0"))

    sample.before_reply = fail
    assert (await deposit(api)).status_code >= 400
    assert (effects(db, tenant_a), stored(db, tenant_a)) == (0, [])
    sample.before_reply = Sample().before_reply
    again = await deposit(api)
    assert (again.status_code, again.headers.get("idempotent-replayed")) == (201, None)
    assert (effects(db, tenant_a), len(stored(db, tenant_a))) == (1, 1)


@pytest.mark.inv("INV-API-03")
async def test_a_serialization_conflict_repeats_the_whole_request(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, sample: Sample
) -> None:
    async def conflict(uow: UnitOfWork) -> None:
        if sample.calls < 3:
            await uow.session.execute(text("DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '40P01'; END $$"))

    sample.before_reply = conflict
    response = await deposit(api)
    assert (response.status_code, response.headers.get("idempotent-replayed")) == (201, None)
    assert (sample.calls, effects(db, tenant_a), len(stored(db, tenant_a))) == (3, 1, 1)


@pytest.mark.inv("INV-API-02")
async def test_a_client_that_left_after_commit_gets_the_answer_on_retry(
    edge: EdgeUnderTest, api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, sample: Sample
) -> None:
    """اتصال پیش از پاسخ بسته می‌شود (`http.disconnect` و `send` ناموفق). کار commit شده و تکرار بازپخش است."""
    payload = json.dumps(BODY).encode()
    host = host_of(tenant_a.ref)
    headers = {
        "host": host,
        "authorization": api.headers["authorization"],
        "content-type": "application/json",
        "content-length": str(len(payload)),
        "idempotency-key": KEY,
    }
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "https",
        "path": DEPOSITS,
        "raw_path": DEPOSITS.encode(),
        "query_string": b"",
        "headers": [(k.encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 40001),
        "server": (host, 443),
        "state": {},
    }
    messages: list[Message] = [{"type": "http.request", "body": payload, "more_body": False}]

    async def receive() -> Message:
        return messages.pop() if messages else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        raise OSError("connection reset by peer")

    with pytest.raises(OSError, match="connection reset"):
        await edge.app(scope, receive, send)
    assert effects(db, tenant_a) == 1
    retry = await deposit(api)
    assert (retry.status_code, retry.headers["idempotent-replayed"]) == (201, "true")
    assert (sample.calls, effects(db, tenant_a)) == (1, 1)


async def test_a_tenant_suspended_after_the_work_still_gets_the_replay(
    edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant
) -> None:
    member = tenant_a.owner
    first = await deposit(await edge.client(member))
    frozen = Member(tenants.set_status(db, tenant_a, TenantStatus.READ_ONLY), member.user_id)
    api = await edge.client(frozen)
    again = await deposit(api)
    assert (again.json(), again.headers["idempotent-replayed"]) == (first.json(), "true")
    assert code(await deposit(api, "another-key-0123456")) == (423, "core.tenant.read_only")
    assert effects(db, tenant_a) == 1


async def test_a_retry_after_the_permission_was_taken_is_forbidden(
    api: httpx.AsyncClient, allow_permissions: Callable[..., Any]
) -> None:
    """پاسخ ذخیره‌شده دادهٔ مستأجر است: کسی که دیگر مجوز ندارد آن را با کلید قدیمی هم نمی‌گیرد."""
    assert (await deposit(api)).status_code == 201
    allow_permissions(set())
    assert code(await deposit(api)) == (403, "core.auth.forbidden")


# ---------------------------------------------------------------- راز و پاسخ بزرگ


@pytest.mark.inv("INV-IDEM-03", "INV-SEC-07")
async def test_a_secret_is_shown_once_and_never_stored(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    first, second = [await api.post("/api/v1/core/secrets", headers={"Idempotency-Key": KEY}) for _ in range(2)]
    assert first.json()["secret"] == "s3cr3t-value"
    assert "secret_shown_once" not in first.json()
    assert second.headers["idempotent-replayed"] == "true"
    assert second.json() == {
        "id": first.json()["id"],
        "name": "hook",
        "nested": {"label": "l", "items": [{"n": 1}]},
        "secret_shown_once": True,
    }
    assert first.json()["recovery_codes"] == ["rc-1", "rc-2"]
    with db.admin() as conn:
        dump = conn.execute(
            "SELECT string_agg(k::text, '') FROM core.idempotency_key k WHERE tenant_id = %s", [tenant_a.id]
        ).fetchone()
    assert not [s for s in ("s3cr3t-value", "tok-1", "p-1", "otpauth", "rc-1", "c0de") if s in str(dump)]


@pytest.mark.inv("INV-IDEM-03", "INV-SEC-07")
async def test_the_database_refuses_a_secret_the_route_forgot(db_router: DbRouter, tenant_a: SeedTenant) -> None:
    """مسیری که `returns_secret` را فراموش کند هم راز را ذخیره نمی‌کند: ماشهٔ پایگاه داده کل کار را برمی‌گرداند."""

    async def handler() -> JSONResponse:
        return JSONResponse({"id": str(tenant_a.id), "client_secret": "x"})

    request = IdempotentRequest(key=KEY, method="POST", route="/t", request_hash=bytes(32))

    async def work() -> None:
        async with unit_of_work(tenants.ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await run_idempotent(uow, request, handler)

    with pytest.raises(ProblemError) as caught:
        await work()
    assert "HK_IDEMPOTENCY_SECRET" in str(caught.value.__cause__)


async def test_a_large_answer_is_replayed_in_full_or_rendered_again(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(idempotency, "MAX_STORED_BODY", 50)
    monkeypatch.setattr(idempotency, "_renderers", {})
    first, second = await deposit(api), await deposit(api)
    assert (second.json(), second.headers["idempotent-replayed"]) == (first.json(), "true")

    async def render(uow: UnitOfWork, resource_id: Any) -> JSONResponse:
        return JSONResponse({"id": str(resource_id), "rendered": True})

    idempotency.register_renderer("core.deposit", render)
    other = "key-large-0123456789"
    created = await deposit(api, other)
    again = await deposit(api, other)
    assert again.json() == {"id": created.json()["id"], "rendered": True}
    assert (again.status_code, again.headers["idempotent-replayed"]) == (201, "true; rendered=current")
    assert [body is None for _, _, body, *_ in stored(db, tenant_a)] == [False, True]
    assert effects(db, tenant_a) == 2


# ---------------------------------------------------------------- نگهبان پایگاه داده


@pytest.mark.inv("INV-IDEM-01", "INV-API-03")
def test_a_key_is_never_committed_without_its_response(db: Database, tenant_a: SeedTenant) -> None:
    with db.connect() as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", [str(tenant_a.id)])
        conn.execute(
            "INSERT INTO core.idempotency_key (tenant_id, principal_id, idem_key, method, route, request_hash,"
            " expires_at) VALUES (core.current_tenant_id(), %s, %s, 'POST', '/t', %s, now() + interval '1 day')",
            [tenant_a.owner.user_id, KEY, bytes(32)],
        )
        with pytest.raises(psycopg.errors.RaiseException, match="HK_IDEMPOTENCY_INCOMPLETE"):
            conn.commit()


@pytest.mark.inv("INV-IDEM-01")
async def test_a_completed_row_never_changes(api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant) -> None:
    assert (await deposit(api)).status_code == 201
    changes = ("response_status = 202", "response_body = NULL", "idem_key = 'another-key-0123456'")
    for change in changes:
        with db.connect() as conn:
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", [str(tenant_a.id)])
            with pytest.raises(psycopg.Error, match="HK_IMMUTABLE"):
                conn.execute(f"UPDATE core.idempotency_key SET {change}".encode())
    with (
        db.connect() as conn,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
    ):
        conn.execute("DELETE FROM core.idempotency_key")


@pytest.mark.inv("INV-IDEM-03", "INV-SEC-07")
@pytest.mark.parametrize("role", ["hk_dispatcher", "hk_readonly"])
def test_no_other_role_reads_the_stored_answers(db: Database, role: str) -> None:
    with db.connect(role) as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("SELECT response_body FROM core.idempotency_key")


async def test_unattended_clients_keep_their_keys_for_a_week(
    edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant
) -> None:
    device = Principal(kind="device", user_id=tenant_a.owner.user_id, device_id=tenant_a.branch_id)
    api = await edge.client(tenant_a.owner, principal=device)
    assert (await deposit(api)).status_code == 201
    assert stored(db, tenant_a)[0][-1] == 7 * 86400


async def test_a_bulk_key_lives_for_a_week(api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant) -> None:
    """ورود دسته‌ای از برنامهٔ دیگر پس از قطعی طولانی هم تکرار می‌شود، حتی با نشست مرورگر."""
    items = {"items": [{"ref": "a", "op": "create", "data": BODY}]}
    response = await api.post(f"{DEPOSITS}/bulk", json=items, headers={"Idempotency-Key": KEY})
    assert response.status_code == 200
    assert stored(db, tenant_a)[0][-1] == 7 * 86400


@pytest.mark.inv("INV-IDEM-02")
async def test_an_expired_key_still_counts_until_it_is_purged(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    first = await deposit(api)
    with db.admin() as conn:
        conn.execute("SET session_replication_role = replica")  # ردیف کامل تغییرناپذیر است؛ فقط ساعت آزمون جلو می‌رود
        conn.execute("UPDATE core.idempotency_key SET created_at = created_at - interval '2 days', expires_at = now()")
    late = await deposit(api)
    assert (late.json(), late.headers["idempotent-replayed"]) == (first.json(), "true")
    with db.admin() as conn:
        conn.execute("DELETE FROM core.idempotency_key")
    fresh = await deposit(api)
    assert (fresh.status_code, fresh.headers.get("idempotent-replayed")) == (201, None)
    assert effects(db, tenant_a) == 2


async def test_a_row_purged_between_two_statements_is_a_busy_key(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """درج به ردیف موجود خورد ولی خواندنش چیزی نیافت: پاک‌سازی میان دو دستور. درخواست از نو می‌آید، نه خطای ۵۰۰."""
    await deposit(api)
    monkeypatch.setattr(route, "_BUSY_KEY_WAIT_S", 0.0)
    with monkeypatch.context() as patch:
        patch.setattr(idempotency, "_STORED", text(f"{idempotency._STORED.text} AND false"))
        assert code(await deposit(api)) == (409, "core.idempotency.in_progress")
    assert (await deposit(api)).headers["idempotent-replayed"] == "true"
    assert effects(db, tenant_a) == 1
