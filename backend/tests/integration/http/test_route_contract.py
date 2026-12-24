"""قرارداد `hk_route` در لبه‌ها: وضعیت، سرآیند خطا، بدنهٔ خام، پاسخ نادرست، کلید بی‌جا و گزینه‌های تراکنش (ADR 0012)."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from structlog.testing import capture_logs
from tests.support import tenants
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.http_probe import PROBE, RAW_LIMIT, Probe, probe_router
from tests.support.http_sample import effects
from tests.support.tenants import Member, SeedTenant

from hesabketab.kernel.context import RequestContext, TenantStatus
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.body import SpooledBody
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db

KEY = {"Idempotency-Key": "retry-retry-retry-2"}
ORIGIN = "https://app.example"
SERIALIZATION_FAILURE = text("DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '40001'; END $$")


@pytest.fixture
def probe() -> Probe:
    return Probe()


@pytest.fixture
async def edge(app_settings: Settings, probe: Probe) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings, probe_router(probe), http=HttpSettings(cors_origins=(ORIGIN,))) as served:
        yield served


def code(response: httpx.Response) -> tuple[int, str]:
    assert response.headers["content-type"] == "application/problem+json", response.text
    return response.status_code, response.json()["code"]


def failing(times: int, probe: Probe) -> Callable[[UnitOfWork], Any]:
    """تا `times` بار برخورد سریالی، سپس موفق."""

    async def act(uow: UnitOfWork) -> None:
        if probe.calls <= times:
            await uow.session.execute(SERIALIZATION_FAILURE)

    return act


# ---------------------------------------------------------------- وضعیت و سرآیند


@pytest.mark.parametrize(("chosen", "expected"), [(None, 201), (200, 200), (202, 202)])
async def test_the_handler_may_choose_the_status(
    api: httpx.AsyncClient, probe: Probe, chosen: int | None, expected: int
) -> None:
    """upsert روی مسیر ۲۰۱: «ساخته شد» و «عوض شد» دو پاسخ‌اند و ۲۰۰ِ آشکار هم انتخاب است."""
    probe.status = chosen
    first = await api.post(f"{PROBE}/status", headers=KEY)
    again = await api.post(f"{PROBE}/status", headers=KEY)
    assert (first.status_code, again.status_code, again.headers["idempotent-replayed"]) == (expected, expected, "true")


@pytest.mark.parametrize("origin", [None, ORIGIN])
async def test_an_unexpected_error_looks_like_every_other_answer(
    api: httpx.AsyncClient, probe: Probe, origin: str | None
) -> None:
    """خطای پیش‌بینی‌نشده هم سرآیند امنیتی و CORS دارد؛ وگرنه برنامه «شبکه قطع است» می‌گوید، نه کد خطا."""

    async def crash(uow: UnitOfWork) -> None:
        raise RuntimeError("boom")

    probe.act = crash
    with capture_logs() as logs:
        response = await api.post(f"{PROBE}/status", headers={"Origin": origin} if origin else {})
    assert code(response) == (500, "core.internal.unexpected")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-request-id"]
    assert response.headers.get("access-control-allow-origin") == origin
    if origin:
        assert "X-Request-Id" in response.headers["access-control-expose-headers"]
    assert len([entry for entry in logs if entry["log_level"] == "error"]) == 1  # یک خطا، یک سطر


async def test_a_retry_starts_with_a_clean_response(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, probe: Probe
) -> None:
    probe.act = failing(1, probe)
    response = await api.post(f"{PROBE}/status", headers=KEY)
    assert (response.status_code, probe.calls, effects(db, tenant_a)) == (201, 2, 1)
    assert "x-attempt-2" in response.headers
    assert "x-attempt-1" not in response.headers


# ---------------------------------------------------------------- پاسخ نادرست handler


@pytest.mark.parametrize("headers", [{}, KEY], ids=["plain", "keyed"])
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (lambda: PlainTextResponse("a,b"), "answers with JSON or nothing"),
        (lambda: StreamingResponse(iter([b"x"]), media_type="text/csv"), "answers with JSON or nothing"),
        (lambda: JSONResponse({"code": "x"}, status_code=409), "reports an error with ProblemError"),
    ],
    ids=["text", "stream", "error"],
)
async def test_a_wrong_answer_fails_with_or_without_a_key(
    api: httpx.AsyncClient,
    db: Database,
    tenant_a: SeedTenant,
    probe: Probe,
    answer: Callable[[], Response],
    reason: str,
    headers: dict[str, str],
) -> None:
    """باگ handler باید در نخستین آزمون دیده شود، نه روزی که کلاینتی کلید می‌فرستد و درخواستش همیشه ۵۰۰ می‌شود."""
    probe.answer = answer()
    with capture_logs() as logs:
        response = await api.post(f"{PROBE}/answer", headers=headers)
    assert code(response) == (500, "core.internal.unexpected")
    assert effects(db, tenant_a) == 0
    assert reason in str(logs)


async def test_an_answer_that_cannot_be_stored_is_our_error(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, probe: Probe
) -> None:
    """U+0000 در پاسخ در jsonb جا نمی‌گیرد. این خطای ماست؛ ۴۲۲ کاربر را دنبال فیلدی می‌فرستاد که نفرستاده است."""
    probe.answer = {"name": "a\x00b"}
    assert code(await api.post(f"{PROBE}/answer", headers=KEY)) == (500, "core.internal.unexpected")
    assert effects(db, tenant_a) == 0


@pytest.mark.inv("INV-SEC-02")
async def test_an_invalid_answer_does_not_log_its_values(api: httpx.AsyncClient) -> None:
    """متن خطای pydantic مقدار فیلد را دارد؛ PIN یا راز از همین راه به لاگ می‌رسید."""
    with capture_logs() as logs:
        response = await api.post(f"{PROBE}/invalid")
    assert code(response) == (500, "core.internal.unexpected")
    assert "hunter2" not in response.text
    assert logs
    for entry in logs:
        error = entry.get("exc_info")
        chain = [error, getattr(error, "__cause__", None)] if isinstance(error, BaseException) else []
        assert "hunter2" not in str(entry) + "".join(map(repr, chain))
    assert "pin (int_parsing)" in str(logs)  # نام فیلد و نوع خطا برای رفع باگ بس است


# ---------------------------------------------------------------- کلیدی که جایی برای ثبتش نیست


@pytest.mark.inv("INV-IDEM-02")
async def test_a_key_without_a_tenant_is_never_dropped_in_silence(
    edge: EdgeUnderTest, tenant_a: SeedTenant, probe: Probe
) -> None:
    """کاربری که عضو این مستأجر نیست جایی برای ردیف کلید ندارد؛ نادیده گرفتن کلید یعنی دو بار انجام شدن بی‌خبر."""
    former = await edge.client(tenant_a.owner, tenant_id=None)
    assert code(await former.post(f"{PROBE}/own-keyed", headers=KEY)) == (404, "core.tenant.not_found")
    assert code(await former.post(f"{PROBE}/own-keyed")) == (404, "core.tenant.not_found")
    assert code(await former.post(f"{PROBE}/own", headers=KEY)) == (400, "core.idempotency.key_invalid")
    assert probe.calls == 0
    assert (await former.post(f"{PROBE}/own")).status_code == 200


async def test_a_route_that_takes_no_key_stores_nothing(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, probe: Probe
) -> None:
    for _ in range(2):
        response = await api.post(f"{PROBE}/pin", headers=KEY)
        assert (response.status_code, response.headers.get("idempotent-replayed")) == (200, None)
    assert probe.calls == 2
    with db.admin() as conn:
        kept = conn.execute("SELECT count(*) FROM core.idempotency_key WHERE tenant_id = %s", [tenant_a.id]).fetchone()
    assert kept == (0,)


# ---------------------------------------------------------------- بدنه


@pytest.mark.parametrize("headers", [{}, KEY], ids=["plain", "keyed"])
async def test_a_route_without_a_body_refuses_one(
    api: httpx.AsyncClient, probe: Probe, headers: dict[str, str]
) -> None:
    async def chunked() -> AsyncIterator[bytes]:
        yield b""
        yield b"[1]"

    async def empty() -> AsyncIterator[bytes]:
        yield b""

    for body in (b"{}", b"x" * 100, chunked()):
        response = await api.post(f"{PROBE}/own", content=body, headers=headers)
        assert code(response) == (400, "core.request.invalid")
    assert probe.calls == 0
    for nothing in (None, b"", empty()):
        assert (await api.post(f"{PROBE}/own", content=nothing, headers=headers)).status_code == 200


@pytest.mark.inv("INV-IDEM-02", "INV-API-02")
@pytest.mark.parametrize("headers", [{}, KEY], ids=["plain", "keyed"])
async def test_a_raw_body_is_streamed_and_read_again_on_a_retry(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, probe: Probe, headers: dict[str, str]
) -> None:
    """قطعهٔ ۵ مگابایتی از سقف JSON بزرگ‌تر است، و تلاش دوباره همان بایت‌ها را می‌بیند، نه بدنهٔ خالی."""
    content = bytes(range(256)) * (5 * 1024 * 4)
    expected = {"part": 3, "size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
    probe.act = failing(2, probe)
    first = await api.put(f"{PROBE}/upload/3", content=content, headers=headers)
    assert (first.status_code, first.json(), probe.calls, effects(db, tenant_a)) == (200, expected, 3, 1)
    again = await api.put(f"{PROBE}/upload/3", content=content, headers=headers)
    assert (again.json(), again.headers.get("idempotent-replayed")) == (expected, "true" if headers else None)
    if headers:
        assert effects(db, tenant_a) == 1
        other = await api.put(f"{PROBE}/upload/3", content=content[:-1] + b"\0", headers=headers)
        assert code(other) == (422, "core.idempotency.key_reused")


async def test_a_raw_body_has_its_own_limit(api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(RAW_LIMIT // 65_536 + 1):
            yield b"x" * 65_536

    for body in (b"x" * (RAW_LIMIT + 1), chunks()):
        refused = await api.put(f"{PROBE}/upload/1", content=body)
        assert code(refused) == (413, "core.request.too_large")
        assert refused.json()["params"] == {"limit_bytes": RAW_LIMIT}
    assert effects(db, tenant_a) == 0


async def test_a_slow_upload_holds_no_connection(app_settings: Settings, tenant_a: SeedTenant, probe: Probe) -> None:
    """بدنه پیش از تراکنش خوانده می‌شود: چهار آپلود کند با استخر دوتایی جلوی کار دیگران را نمی‌گیرند."""
    release = asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        yield b"x"
        await release.wait()
        yield b"y"

    assert app_settings.db is not None
    small = app_settings.model_copy(update={"db": app_settings.db.model_copy(update={"pool_size": 2})})
    async with serving(small, probe_router(probe)) as edge:
        api = await edge.client(tenant_a.owner)
        uploads = [asyncio.create_task(api.put(f"{PROBE}/upload/{n}", content=slow())) for n in range(4)]
        await asyncio.sleep(0.2)
        assert (await api.post(f"{PROBE}/status")).status_code == 201
        release.set()
        assert [a.json()["size"] for a in await asyncio.gather(*uploads)] == [2] * 4


async def test_a_large_body_is_hashed_only_after_the_permission(
    edge: EdgeUnderTest, tenant_a: SeedTenant, allow_permissions: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def never(*arguments: Any) -> Any:
        raise AssertionError("the body of a member without the permission is not read")

    monkeypatch.setattr(SpooledBody, "read", never)
    allow_permissions({"core.member.read"})
    api = await edge.client(tenant_a.owner)
    refused = await api.put(f"{PROBE}/upload/1", content=b"x" * 1_000_000, headers=KEY)
    assert code(refused) == (403, "core.auth.forbidden")


# ---------------------------------------------------------------- گزینه‌های تراکنش


async def test_the_isolation_of_the_policy_is_the_one_of_the_transaction(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, probe: Probe
) -> None:
    probe.act = failing(1, probe)
    response = await api.post(f"{PROBE}/serial")
    assert (response.json(), probe.calls, effects(db, tenant_a)) == ({"isolation": "serializable"}, 2, 1)


@pytest.mark.parametrize("headers", [{}, KEY], ids=["plain", "keyed"])
async def test_a_handler_that_is_not_safe_to_repeat_runs_once(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, probe: Probe, headers: dict[str, str]
) -> None:
    probe.act = failing(1, probe)
    refused = await api.post(f"{PROBE}/once", headers=headers)
    assert (code(refused)[0], refused.json()["retryable"]) == (409, True)
    assert (probe.calls, effects(db, tenant_a)) == (1, 0)


@pytest.mark.inv("INV-IDEM-02", "INV-API-02")
async def test_a_serializable_race_on_one_key_has_one_winner(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, probe: Probe
) -> None:
    """snapshot تراکنش دوم ردیف کلید اول را نمی‌بیند (40001). پاسخ باید بازپخش باشد، حتی وقتی تکرار handler مجاز نیست."""

    async def slow(uow: UnitOfWork) -> None:
        await asyncio.sleep(0.2)

    probe.act = slow
    answers = await race(8, lambda _: api.post(f"{PROBE}/once", headers=KEY))
    assert [a.status_code for a in answers if not isinstance(a, Exception)] == [200] * 8
    replayed = [a.headers.get("idempotent-replayed") for a in answers if not isinstance(a, Exception)]
    assert (replayed.count(None), replayed.count("true")) == (1, 7)
    assert (probe.calls, effects(db, tenant_a)) == (1, 1)


@pytest.mark.inv("INV-API-11")
@pytest.mark.parametrize("headers", [{}, KEY], ids=["plain", "keyed"])
async def test_only_a_listed_route_writes_in_a_read_only_tenant(
    edge: EdgeUnderTest, db: Database, tenant_a: SeedTenant, headers: dict[str, str]
) -> None:
    frozen = Member(tenants.set_status(db, tenant_a, TenantStatus.READ_ONLY), tenant_a.owner.user_id)
    api = await edge.client(frozen)
    assert (await api.post("/api/v1/core/exports", headers=headers)).status_code == 200
    # سیاست مسیر بس نیست: پایگاه داده نام مسیر را خودش می‌سنجد
    for name in ("unlisted", "status"):
        response = await api.post(f"{PROBE}/{name}", headers=headers and {"Idempotency-Key": f"{name}-0123456789"})
        assert code(response) == (423, "core.tenant.read_only")
    assert effects(db, tenant_a) == 1


# ---------------------------------------------------------------- مسیر


async def test_a_trailing_slash_is_not_another_name(api: httpx.AsyncClient, probe: Probe) -> None:
    """تغییر مسیر پشت پراکسی به http:// می‌رفت و گواهی و بدنه را بی‌رمز می‌فرستاد."""
    response = await api.post(f"{PROBE}/own/", headers=KEY)
    assert (response.status_code, "location" in response.headers, probe.calls) == (404, False, 0)


async def test_a_refusal_of_the_handler_keeps_its_headers(api: httpx.AsyncClient, probe: Probe) -> None:
    async def refuse(uow: UnitOfWork) -> None:
        assert isinstance(uow.ctx, RequestContext)
        raise ProblemError(ErrorCode.DB_BUSY, headers={"Retry-After": "7"})

    probe.act = refuse
    refused = await api.post(f"{PROBE}/status", headers=KEY | {"X-Request-Id": str(uuid4())})
    assert (refused.status_code, refused.headers["retry-after"]) == (503, "7")
