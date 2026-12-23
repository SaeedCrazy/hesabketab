"""پاسخ خطای RFC 9457 (`application/problem+json`؛ ۰۱ §۵-۲۲-۲، INV-API-04).

هر پاسخ خطا problem+json با `code` موجود در کاتالوگ است و هرگز stack trace ندارد. `title` و `detail` به زبان
`Accept-Language` (پیش‌فرض `fa`) هستند. نگاشت SQLSTATE پایگاه داده (`kernel.http.db_errors`) با UnitOfWork در
فاز ۱ می‌آید.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import Any

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from hesabketab.kernel.http.errors import CATALOG, ErrorCode

__all__ = [
    "PROBLEM_MEDIA_TYPE",
    "FieldError",
    "Problem",
    "ProblemError",
    "install_problem_handlers",
    "problem_response",
]

PROBLEM_MEDIA_TYPE = "application/problem+json"
_TYPE_PREFIX = "/api/v1/meta/errors/"
log = structlog.get_logger("hesabketab.http")

_STATUS_CODES: Mapping[int, ErrorCode] = {
    400: ErrorCode.REQUEST_INVALID,
    401: ErrorCode.AUTH_UNAUTHENTICATED,
    403: ErrorCode.AUTH_FORBIDDEN,
    404: ErrorCode.RESOURCE_NOT_FOUND,
    405: ErrorCode.REQUEST_METHOD_NOT_ALLOWED,
    409: ErrorCode.REQUEST_CONFLICT,
    412: ErrorCode.CONCURRENCY_STALE,
    413: ErrorCode.REQUEST_TOO_LARGE,
    415: ErrorCode.REQUEST_UNSUPPORTED_MEDIA_TYPE,
    422: ErrorCode.VALIDATION_FAILED,
    429: ErrorCode.RATE_LIMIT_EXCEEDED,
    503: ErrorCode.SERVICE_UNAVAILABLE,
}


class FieldError(BaseModel):
    model_config = ConfigDict(frozen=True)

    pointer: str  # JSON Pointer (RFC 6901) به فیلد ورودی
    code: str
    detail: str


class Problem(BaseModel):
    """بدنهٔ problem+json (۰۱ §۵-۲۲-۲)."""

    model_config = ConfigDict(frozen=True)

    type: str
    title: str
    status: int
    detail: str
    instance: str | None = None
    code: str
    params: dict[str, Any] = Field(default_factory=dict)
    errors: list[FieldError] | None = None
    retryable: bool
    trace_id: str | None = None


class ProblemError(Exception):
    """استثنای دامنه/kernel که به problem+json تبدیل می‌شود."""

    def __init__(
        self,
        code: ErrorCode,
        *,
        params: Mapping[str, Any] | None = None,
        errors: Sequence[FieldError] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(code.value)
        self.code = code
        self.params = dict(params or {})
        self.errors = list(errors) if errors is not None else None
        self.headers = dict(headers or {})


def negotiate_language(request: Request) -> str:
    header = request.headers.get("accept-language", "")
    first = header.split(",", 1)[0].strip().lower()
    return "en" if first.startswith("en") else "fa"


def build_problem(
    request: Request,
    code: ErrorCode,
    *,
    params: Mapping[str, Any] | None = None,
    errors: Sequence[FieldError] | None = None,
    status: int | None = None,
) -> Problem:
    """`status` فقط برای وضعیت HTTP بی کد اختصاصی است (`_on_http`)؛ وگرنه وضعیت کاتالوگ."""
    definition = CATALOG[code]
    lang = negotiate_language(request)
    request_id = getattr(request.state, "hk_request_id", None)
    return Problem(
        type=_TYPE_PREFIX + code.value,
        title=definition.title(lang),
        status=status if status is not None else definition.status,
        detail=definition.detail(lang),
        instance=f"urn:hk:request:{request_id}" if request_id else None,
        code=code.value,
        params=dict(params or {}),
        errors=list(errors) if errors is not None else None,
        retryable=definition.retryable,
    )


def problem_response(
    request: Request,
    code: ErrorCode,
    *,
    params: Mapping[str, Any] | None = None,
    errors: Sequence[FieldError] | None = None,
    headers: Mapping[str, str] | None = None,
    status: int | None = None,
) -> JSONResponse:
    problem = build_problem(request, code, params=params, errors=errors, status=status)
    return JSONResponse(
        problem.model_dump(mode="json", exclude_none=True),
        status_code=problem.status,
        media_type=PROBLEM_MEDIA_TYPE,
        headers=dict(headers or {}),
    )


def _pointer(loc: Sequence[int | str]) -> str:
    parts = [str(p) for p in loc]
    if parts and parts[0] in {"body", "query", "path", "header", "cookie"}:
        parts = parts[1:] if parts[0] == "body" else parts
    escaped = (p.replace("~", "~0").replace("/", "~1") for p in parts)
    return "/" + "/".join(escaped)


async def _on_problem(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ProblemError)  # noqa: S101  # ثبت‌شده فقط برای همین نوع
    return problem_response(request, exc.code, params=exc.params, errors=exc.errors, headers=exc.headers)


async def _on_http(request: Request, exc: Exception) -> Response:
    """وضعیت HTTP استثنا همیشه همان می‌ماند؛ وضعیت بی کد اختصاصی کد عمومی دستهٔ خودش (4xx یا 5xx) را می‌گیرد."""
    assert isinstance(exc, StarletteHTTPException)  # noqa: S101
    headers = dict(exc.headers or {})
    if exc.status_code < HTTPStatus.BAD_REQUEST:  # تغییر مسیر یا 304: خطا نیست و بدنه ندارد
        return Response(status_code=exc.status_code, headers=headers)
    server_error = exc.status_code >= HTTPStatus.INTERNAL_SERVER_ERROR
    fallback = ErrorCode.INTERNAL_UNEXPECTED if server_error else ErrorCode.REQUEST_INVALID
    code = _STATUS_CODES.get(exc.status_code, fallback)
    return problem_response(request, code, headers=headers, status=exc.status_code)


async def _on_validation(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, RequestValidationError)  # noqa: S101
    errors = [
        FieldError(pointer=_pointer(err.get("loc", ())), code=f"core.validation.{err.get('type', 'invalid')}",
                   detail=str(err.get("msg", "")))
        for err in exc.errors()
    ]  # fmt: skip
    return problem_response(request, ErrorCode.VALIDATION_FAILED, errors=errors)


async def _on_unexpected(request: Request, exc: Exception) -> JSONResponse:
    # جزئیات فقط در لاگ (با request_id)؛ پاسخ هرگز stack یا متن استثنا ندارد (INV-API-04)
    log.error("unhandled_exception", exc_info=exc, path=request.url.path)
    return problem_response(request, ErrorCode.INTERNAL_UNEXPECTED)


def install_problem_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ProblemError, _on_problem)
    app.add_exception_handler(StarletteHTTPException, _on_http)
    app.add_exception_handler(RequestValidationError, _on_validation)
    app.add_exception_handler(Exception, _on_unexpected)
