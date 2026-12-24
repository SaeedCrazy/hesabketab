"""problem+json (RFC 9457؛ INV-API-04) و سلامت بدون پایگاه داده (۰۱ §۵-۲۲-۲، §۶)."""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from decimal import Decimal
from http import HTTPStatus
from typing import Annotated, Any
from uuid import UUID

import psycopg
import pytest
import structlog
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from httpx2 import Response
from pydantic import BaseModel, Field
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.types import Message, Receive, Scope, Send
from tests.support.doubles import db_error
from tests.support.http import SnapshotRouter

from hesabketab.app import create_app
from hesabketab.contracts.dto import Dto
from hesabketab.kernel.context import TenantRef, TenantStatus
from hesabketab.kernel.http.errors import CATALOG, CODE_RE, ErrorCode
from hesabketab.kernel.http.middleware import RequestContextMiddleware
from hesabketab.kernel.http.problem import MAX_PROBLEM_ERRORS, PROBLEM_MEDIA_TYPE, ProblemError
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.settings import DbSettings, SecretRef, Settings

DEAD_DSN = "host=127.0.0.1 port=1 dbname=nowhere user=nobody connect_timeout=1"


class _Body(BaseModel):
    amount: Decimal
    note: str


class _Line(Dto):
    qty: int
    price: int
    tags: Annotated[tuple[int, ...], Field(max_length=20)] = ()


class _Order(Dto):
    mobile: str
    lines: Annotated[tuple[_Line, ...], Field(max_length=2000)] = ()


DATABASE_ERRORS: dict[str, Callable[[], Exception]] = {
    "field": lambda: DBAPIError("SELECT 1", None, db_error("P0001", "HK_SETTING_TYPE: x")),
    "custom_field": lambda: DBAPIError("SELECT 1", None, db_error("P0001", "HK_CF_INVALID_VALUE: x")),
    "pool": lambda: PoolTimeoutError("QueuePool limit"),
    "driver": lambda: psycopg.OperationalError("connection refused at db.internal"),
}


def _app(monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    monkeypatch.setenv("HK_T_DEAD_DSN", DEAD_DSN)
    settings = Settings(
        deployment="test", role=Role.API, db=DbSettings(url_primary=SecretRef.parse("env://HK_T_DEAD_DSN"))
    )
    app = create_app(Plane.DATA, Role.API, settings=settings)

    async def boom() -> None:
        raise RuntimeError("internal secret detail")

    async def conflict() -> None:
        raise ProblemError(ErrorCode.DB_UNAVAILABLE, params={"cell": "cell-01"}, headers={"Retry-After": "3"})

    async def validated(body: _Body) -> dict[str, str]:
        return {"amount": str(body.amount)}

    async def raise_status(status: int) -> None:
        raise HTTPException(status, detail="raised detail", headers={"X-HK-Test": "kept"})

    async def ordered(body: _Order) -> dict[str, int]:
        return {"lines": len(body.lines)}

    async def database(kind: str) -> None:
        raise DATABASE_ERRORS[kind]()

    app.add_api_route("/t/order", ordered, methods=["POST"])
    app.add_api_route("/t/database/{kind}", database, methods=["GET"])
    app.add_api_route("/t/boom", boom, methods=["GET"])
    app.add_api_route("/t/http/{status}", raise_status, methods=["GET"])
    app.add_api_route("/t/problem", conflict, methods=["GET"])
    app.add_api_route("/t/validated", validated, methods=["POST"])
    return app


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    app = _app(monkeypatch)
    with TestClient(app, raise_server_exceptions=False) as c:
        host = TenantRef(UUID(int=1), "testserver", "local", TenantStatus.ACTIVE)
        app.state.hk_http = replace(app.state.hk_http, tenant_router=SnapshotRouter({"testserver": host}))
        yield c


def _assert_problem(resp: Response, code: ErrorCode) -> dict[str, object]:
    assert resp.headers["content-type"] == PROBLEM_MEDIA_TYPE
    body = resp.json()
    definition = CATALOG[code]
    assert resp.status_code == definition.status == body["status"]
    assert body["code"] == code.value
    assert body["type"] == f"/api/v1/meta/errors/{code.value}"
    assert body["retryable"] is definition.retryable
    assert body["instance"] == f"urn:hk:request:{resp.headers['x-request-id']}"
    assert {"title", "detail"} <= body.keys()
    return dict(body)


@pytest.mark.inv("INV-API-04")
def test_unknown_route_is_problem_404_in_persian_by_default(client: TestClient) -> None:
    body = _assert_problem(client.get("/api/v1/nope"), ErrorCode.RESOURCE_NOT_FOUND)
    assert body["title"] == CATALOG[ErrorCode.RESOURCE_NOT_FOUND].title_fa


def test_accept_language_en(client: TestClient) -> None:
    body = _assert_problem(client.get("/api/v1/nope", headers={"Accept-Language": "en-US,en;q=0.9"}),
                           ErrorCode.RESOURCE_NOT_FOUND)  # fmt: skip
    assert body["title"] == "Not found"


_ERROR_STATUSES = [s for s in HTTPStatus if s >= HTTPStatus.BAD_REQUEST]
_DEDICATED = {
    401: ErrorCode.AUTH_UNAUTHENTICATED,
    403: ErrorCode.AUTH_FORBIDDEN,
    409: ErrorCode.REQUEST_CONFLICT,
    412: ErrorCode.CONCURRENCY_STALE,
    415: ErrorCode.REQUEST_UNSUPPORTED_MEDIA_TYPE,
    429: ErrorCode.RATE_LIMIT_EXCEEDED,
    503: ErrorCode.SERVICE_UNAVAILABLE,
}


@pytest.mark.parametrize("status", _ERROR_STATUSES, ids=lambda s: str(int(s)))
def test_http_exception_keeps_its_status(client: TestClient, status: HTTPStatus) -> None:
    """`HTTPException(401)` پیش‌تر 400 و `HTTPException(502)` پیش‌تر 500 می‌شد."""
    resp = client.get(f"/t/http/{int(status)}")
    assert resp.headers["content-type"] == PROBLEM_MEDIA_TYPE
    body = resp.json()
    assert resp.status_code == status == body["status"]
    assert resp.headers["x-hk-test"] == "kept"
    assert "raised detail" not in resp.text
    code = ErrorCode(body["code"])
    if status in _DEDICATED:
        assert code is _DEDICATED[status]
    if CATALOG[code].status != status:  # وضعیت بی کد اختصاصی: کد عمومی دستهٔ خودش
        assert code is (ErrorCode.INTERNAL_UNEXPECTED if status >= 500 else ErrorCode.REQUEST_INVALID)


def test_http_exception_below_400_is_not_an_error(client: TestClient) -> None:
    resp = client.get("/t/http/304")
    assert resp.status_code == 304
    assert resp.content == b""


def test_method_not_allowed(client: TestClient) -> None:
    _assert_problem(client.post("/healthz"), ErrorCode.REQUEST_METHOD_NOT_ALLOWED)


@pytest.mark.inv("INV-API-04")
def test_unexpected_exception_has_no_stack_or_message(client: TestClient) -> None:
    resp = client.get("/t/boom")
    body = _assert_problem(resp, ErrorCode.INTERNAL_UNEXPECTED)
    assert "internal secret detail" not in resp.text
    assert "Traceback" not in resp.text
    assert body["retryable"] is False


def test_problem_error_carries_params_and_headers(client: TestClient) -> None:
    resp = client.get("/t/problem")
    body = _assert_problem(resp, ErrorCode.DB_UNAVAILABLE)
    assert body["params"] == {"cell": "cell-01"}
    assert resp.headers["retry-after"] == "3"


def test_validation_errors_point_at_fields(client: TestClient) -> None:
    resp = client.post("/t/validated", json={"amount": "not-a-number"})
    body = _assert_problem(resp, ErrorCode.VALIDATION_FAILED)
    errors = body["errors"]
    assert isinstance(errors, list)
    pointers = {e["pointer"] for e in errors}
    assert pointers == {"/amount", "/note"}
    assert all(CODE_RE.fullmatch(e["code"]) for e in errors)


@pytest.mark.parametrize("content", ["{", "", '{"amount": 1,}', "[" * 100_000], ids=["cut", "empty", "comma", "deep"])
def test_a_body_that_is_not_json_is_a_bad_request(client: TestClient, content: str) -> None:
    """جای خطای تجزیه شمارهٔ نویسه است؛ پیش‌تر مثل فیلدی به نام `1` به فرم می‌رسید."""
    resp = client.post("/t/validated", content=content, headers={"Content-Type": "application/json"})
    if content:
        assert "errors" not in _assert_problem(resp, ErrorCode.REQUEST_INVALID)
    else:
        body: dict[str, Any] = _assert_problem(resp, ErrorCode.VALIDATION_FAILED)
        assert [(e["pointer"], e["code"]) for e in body["errors"]] == [("", "core.validation.missing")]


def test_an_error_of_the_whole_body_has_the_empty_pointer(client: TestClient) -> None:
    """RFC 6901: رشتهٔ خالی کل سند است و `/` کلیدی با نام خالی."""
    body: dict[str, Any] = _assert_problem(client.post("/t/validated", json=[]), ErrorCode.VALIDATION_FAILED)
    assert [e["pointer"] for e in body["errors"]] == [""]


@pytest.mark.parametrize(
    ("kind", "code", "field"),
    [
        ("field", ErrorCode.VALIDATION_FAILED, ("/value", "core.setting.invalid_value")),
        ("custom_field", ErrorCode.VALIDATION_FAILED, ("/custom_fields", "core.custom_field.invalid_value")),
        ("pool", ErrorCode.DB_BUSY, None),
        ("driver", ErrorCode.DB_UNAVAILABLE, None),
    ],
)
def test_a_database_error_outside_a_unit_of_work_has_the_same_answer(
    client: TestClient, kind: str, code: ErrorCode, field: tuple[str, str] | None
) -> None:
    resp = client.get(f"/t/database/{kind}")
    body: dict[str, Any] = _assert_problem(resp, code)
    assert [(e["pointer"], e["code"]) for e in body.get("errors", [])] == ([field] if field else [])
    assert "db.internal" not in resp.text


# هر بدنه حداکثر ۲ مگابایت است (سقف JSON، ۰۱ §۵) و بیشترین خطای ممکن را می‌سازد
_WRONG_LINE = {"qty": "x", "price": "x", "tags": ["x"] * 20} | {f"k{i}": 0 for i in range(20)}
HOSTILE_BODIES: dict[str, Any] = {
    "unknown_keys": {f"k{i}": 0 for i in range(150_000)},
    "too_many_items": {"mobile": "x", "lines": [0] * 690_000},
    "every_item_wrong": {"mobile": "x", "lines": [_WRONG_LINE] * 2000},
    "bad_text": {"mobile": "x", "lines": [{"qty": "\x00"}] * 2000},
}


@pytest.mark.parametrize("kind", HOSTILE_BODIES)
def test_a_hostile_body_costs_little(client: TestClient, kind: str) -> None:
    """پیش‌تر یک بدنهٔ ۲ مگابایتی پاسخ ۱۲۴ مگابایتی می‌ساخت و حلقهٔ رویداد را ۱۳ ثانیه نگه می‌داشت."""
    content = json.dumps(HOSTILE_BODIES[kind])
    assert len(content) <= 2 * 1024 * 1024  # بزرگ‌تر از این ۴۱۳ می‌گیرد
    started = time.perf_counter()
    resp = client.post("/t/order", content=content, headers={"Content-Type": "application/json"})
    elapsed = time.perf_counter() - started
    body: dict[str, Any] = _assert_problem(resp, ErrorCode.VALIDATION_FAILED)
    assert 0 < len(body["errors"]) <= MAX_PROBLEM_ERRORS
    assert body.get("errors_truncated", False) is (kind == "every_item_wrong")
    assert len(resp.content) < 32 * 1024
    assert elapsed < 2, elapsed


def test_the_errors_list_says_when_it_was_cut(client: TestClient) -> None:
    def post(wrong: int) -> dict[str, Any]:
        lines = [{"qty": "x", "price": 1}] * wrong
        return dict(client.post("/t/order", json={"mobile": "x", "lines": lines}).json())

    whole, cut = post(MAX_PROBLEM_ERRORS), post(MAX_PROBLEM_ERRORS + 1)
    assert len(whole["errors"]) == len(cut["errors"]) == MAX_PROBLEM_ERRORS
    assert "errors_truncated" not in whole
    assert cut["errors_truncated"] is True
    assert cut["errors"][0]["pointer"] == "/lines/0/qty"


TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
SPAN = "00f067aa0ba902b7"


@pytest.mark.parametrize(
    ("header", "kept"),
    [
        (f"00-{TRACE}-{SPAN}-01", True),
        (f"cc-{TRACE}-{SPAN}-01-future", True),
        (f"00-{TRACE}-{SPAN}-01-extra", False),
        (f"ff-{TRACE}-{SPAN}-01", False),
        (f"00-{'0' * 32}-{SPAN}-01", False),
        (f"00-{TRACE}-{'0' * 16}-01", False),
        (f"00-{TRACE.upper()}-{SPAN}-01", False),
        (f"00-{TRACE}", False),
        ("", False),
    ],
)
@pytest.mark.inv("INV-API-04")
def test_an_unexpected_error_carries_the_trace_id_of_its_log(
    client: TestClient, header: str, kept: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """۰۱ §۵-۵: پاسخ ۵۰۰ stack ندارد و `trace_id` آن همان است که در لاگ آمده است."""
    logged: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "hesabketab.kernel.http.middleware.log.error",
        lambda *_, **__: logged.append(structlog.contextvars.get_contextvars()),
    )
    body = _assert_problem(client.get("/t/boom", headers={"traceparent": header}), ErrorCode.INTERNAL_UNEXPECTED)
    assert (body["trace_id"] == TRACE) is kept
    assert re.fullmatch(r"(?!0{32})[0-9a-f]{32}", str(body["trace_id"]))
    assert [context["trace_id"] for context in logged] == [body["trace_id"]]


@pytest.mark.inv("INV-TEN-08")
async def test_context_reset_after_request() -> None:
    """دو درخواست پیاپی در یک task (اتصال keep-alive): زمینهٔ لاگ درخواست نخست به دومی و به بیرون نمی‌رسد."""
    seen: list[dict[str, Any]] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(structlog.contextvars.get_contextvars())
        structlog.contextvars.bind_contextvars(request_id="changed inside")
        if scope["path"] == "/boom":
            raise RuntimeError("x")
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def receive() -> Message:
        return {"type": "http.disconnect"}

    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    structlog.contextvars.clear_contextvars()
    middleware = RequestContextMiddleware(app)
    for path in ("/ok", "/boom", "/ok"):
        await middleware({"type": "http", "path": path, "method": "GET", "headers": []}, receive, send)
        assert structlog.contextvars.get_contextvars() == {}
    assert [m["status"] for m in sent if m["type"] == "http.response.start"] == [204, 500, 204]
    assert len({context["request_id"] for context in seen}) == len({context["trace_id"] for context in seen}) == 3


def test_request_id_is_echoed_when_valid_and_generated_otherwise(client: TestClient) -> None:
    resp = client.get("/healthz", headers={"X-Request-Id": "req-0123456789abcdef"})
    assert resp.headers["x-request-id"] == "req-0123456789abcdef"
    resp = client.get("/healthz", headers={"X-Request-Id": "bad id\twith spaces"})
    generated = UUID(resp.headers["x-request-id"])
    assert generated.version == 7


def test_liveness_needs_no_database(client: TestClient) -> None:
    for path in ("/healthz", "/api/v1/system/health/live"):
        resp = client.get(path)
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}


def test_readiness_reports_unavailable_database(client: TestClient) -> None:
    for path in ("/readyz", "/api/v1/system/health/ready"):
        resp = client.get(path)
        body = _assert_problem(resp, ErrorCode.SERVICE_NOT_READY)
        assert body["params"] == {"checks": {"database": "unavailable", "schema": "unknown"}}
        assert resp.headers["retry-after"] == "5"


def test_openapi_has_no_external_docs_and_stable_operation_ids(client: TestClient) -> None:
    assert client.get("/docs").status_code == 404
    spec = client.get("/api/v1/meta/openapi.json").json()
    assert spec["openapi"].startswith("3.1")
    ops = {op["operationId"] for path in spec["paths"].values() for op in path.values()}
    assert {"system_health_live", "system_health_ready"} <= ops
    assert "/healthz" not in spec["paths"]


def test_create_app_rejects_role_from_other_plane() -> None:
    with pytest.raises(ValueError, match="does not run on"):
        create_app(Plane.CONTROL, Role.API)
    with pytest.raises(ValueError, match="does not run on"):
        create_app(Plane.DATA, Role.PLATFORM_API)


async def test_an_app_without_settings_does_not_serve() -> None:
    """چنین برنامه‌ای فقط مسیرها و سند را دارد؛ میان‌افزارهایش پراکسی و سقف‌های این نصب را نمی‌شناسند."""
    app = create_app(Plane.DATA, Role.API)
    with pytest.raises(RuntimeError, match="without settings"):
        async with app.router.lifespan_context(app):
            raise AssertionError


def test_role_loads_only_enabled_modules() -> None:
    assert "platform" in create_app(Plane.CONTROL, Role.PLATFORM_API).state.hk_modules
    edge = create_app(Plane.DATA, Role.EDGE).state.hk_modules
    assert "ledger" not in edge
    assert "pos" in edge
    assert "platform" not in create_app(Plane.DATA, Role.API).state.hk_modules
