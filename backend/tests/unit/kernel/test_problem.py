"""problem+json (RFC 9457؛ INV-API-04) و سلامت بدون پایگاه داده (۰۱ §۵-۲۲-۲، §۶)."""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from http import HTTPStatus
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from httpx2 import Response
from pydantic import BaseModel

from hesabketab.app import create_app
from hesabketab.kernel.http.errors import CATALOG, CODE_RE, ErrorCode
from hesabketab.kernel.http.problem import PROBLEM_MEDIA_TYPE, ProblemError
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.settings import DbSettings, SecretRef, Settings

DEAD_DSN = "host=127.0.0.1 port=1 dbname=nowhere user=nobody connect_timeout=1"


class _Body(BaseModel):
    amount: Decimal
    note: str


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

    app.add_api_route("/t/boom", boom, methods=["GET"])
    app.add_api_route("/t/http/{status}", raise_status, methods=["GET"])
    app.add_api_route("/t/problem", conflict, methods=["GET"])
    app.add_api_route("/t/validated", validated, methods=["POST"])
    return app


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    with TestClient(_app(monkeypatch), raise_server_exceptions=False) as c:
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


def test_catalog_codes_follow_r_err() -> None:
    for code, definition in CATALOG.items():
        assert CODE_RE.fullmatch(code.value)
        assert code.value.startswith("core.")
        is_internal = code.value.split(".")[1] == "internal"
        assert is_internal == (definition.status == 500) == (definition.category == "internal")
        assert definition.title_fa
        assert definition.title_en
    assert set(CATALOG) == set(ErrorCode)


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


def test_role_loads_only_enabled_modules() -> None:
    assert "platform" in create_app(Plane.CONTROL, Role.PLATFORM_API).state.hk_modules
    edge = create_app(Plane.DATA, Role.EDGE).state.hk_modules
    assert "ledger" not in edge
    assert "pos" in edge
    assert "platform" not in create_app(Plane.DATA, Role.API).state.hk_modules
