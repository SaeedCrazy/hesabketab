"""پاسخ خطای RFC 9457 (`application/problem+json`؛ ۰۱ §۵-۲۲-۲، INV-API-04).

هر پاسخ خطا problem+json با `code` موجود در کاتالوگ است و هرگز stack trace ندارد. `title` و `detail` به زبان
`Accept-Language` (پیش‌فرض `fa`) هستند. خطای پایگاه داده، چه از درون UnitOfWork و چه بیرون آن، با
`kernel.http.db_errors` به همان کد کاتالوگ تبدیل می‌شود. `errors` سقف دارد: تعداد خطا را بدنهٔ درخواست تعیین می‌کند.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import Any

import psycopg
import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from starlette.exceptions import HTTPException as StarletteHTTPException

from hesabketab.kernel.http.db_errors import map_db_error
from hesabketab.kernel.http.errors import CATALOG, ErrorCode, FieldError, ProblemError, render_detail

__all__ = [
    "MAX_LOGGED_PATH",
    "MAX_PROBLEM_ERRORS",
    "PROBLEM_MEDIA_TYPE",
    "FieldError",
    "Problem",
    "ProblemError",
    "install_problem_handlers",
    "problem_response",
]

PROBLEM_MEDIA_TYPE = "application/problem+json"
MAX_LOGGED_PATH = 512
MAX_PROBLEM_ERRORS = 50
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


# نوع خطای pydantic → کد فیلد کاتالوگ. نوع ناشناخته «مقدار نادرست» است؛ متن انگلیسی pydantic هرگز به کاربر نمی‌رسد.
_FIELD_CODES: Mapping[str, ErrorCode] = {
    "missing": ErrorCode.VALIDATION_MISSING,
    "extra_forbidden": ErrorCode.VALIDATION_EXTRA_FORBIDDEN,
    "enum": ErrorCode.VALIDATION_CHOICE,
    "literal_error": ErrorCode.VALIDATION_CHOICE,
    "union_tag_invalid": ErrorCode.VALIDATION_CHOICE,
    "greater_than": ErrorCode.VALIDATION_RANGE,
    "greater_than_equal": ErrorCode.VALIDATION_RANGE,
    "less_than": ErrorCode.VALIDATION_RANGE,
    "less_than_equal": ErrorCode.VALIDATION_RANGE,
    "string_too_short": ErrorCode.VALIDATION_TOO_SHORT,
    "too_short": ErrorCode.VALIDATION_TOO_SHORT,
    "string_too_long": ErrorCode.VALIDATION_TOO_LONG,
    "too_long": ErrorCode.VALIDATION_TOO_LONG,
    "string_pattern_mismatch": ErrorCode.VALIDATION_PATTERN,
    "int_type": ErrorCode.VALIDATION_INTEGER,
    "int_parsing": ErrorCode.VALIDATION_INTEGER,
    "int_from_float": ErrorCode.VALIDATION_INTEGER,
    "date_type": ErrorCode.VALIDATION_DATE,
    "date_parsing": ErrorCode.VALIDATION_DATE,
    "date_from_datetime_parsing": ErrorCode.VALIDATION_DATE,
    "date_from_datetime_inexact": ErrorCode.VALIDATION_DATE,
    "datetime_parsing": ErrorCode.VALIDATION_DATE,
    "datetime_from_date_parsing": ErrorCode.VALIDATION_DATE,
    "timezone_aware": ErrorCode.VALIDATION_DATE,
    "uuid_type": ErrorCode.VALIDATION_UUID,
    "uuid_parsing": ErrorCode.VALIDATION_UUID,
    "decimal_string": ErrorCode.VALIDATION_DECIMAL_STRING,
    "amount_format": ErrorCode.VALIDATION_AMOUNT_FORMAT,
    "qty_format": ErrorCode.VALIDATION_QTY_FORMAT,
    "rate_format": ErrorCode.VALIDATION_RATE_FORMAT,
}


_CODE_VALUES = frozenset(c.value for c in ErrorCode)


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
    errors_truncated: bool | None = None  # فقط وقتی هست که خطاهای دیگری هم بوده و در `errors` نیامده است
    retryable: bool
    trace_id: str | None = None


def negotiate_language(request: Request) -> str:
    header = request.headers.get("accept-language", "")
    first = header.split(",", 1)[0].strip().lower()
    return "en" if first.startswith("en") else "fa"


def _localised(error: FieldError, lang: str) -> FieldError:
    if error.detail or error.code not in _CODE_VALUES:
        return error
    return error.model_copy(update={"detail": CATALOG[ErrorCode(error.code)].detail(lang)})


def build_problem(
    request: Request,
    code: ErrorCode,
    *,
    params: Mapping[str, Any] | None = None,
    errors: Sequence[FieldError] | None = None,
    status: int | None = None,
) -> Problem:
    """`params` با `encode_params` ساخته شده است. `status` فقط برای وضعیت HTTP بی کد اختصاصی است (`_on_http`)."""
    definition = CATALOG[code]
    lang = negotiate_language(request)
    request_id = getattr(request.state, "hk_request_id", None)
    encoded = dict(params or {})
    return Problem(
        type=_TYPE_PREFIX + code.value,
        title=definition.title(lang),
        status=status if status is not None else definition.status,
        detail=render_detail(code, lang, encoded),
        instance=f"urn:hk:request:{request_id}" if request_id else None,
        code=code.value,
        params=encoded,
        errors=[_localised(e, lang) for e in errors[:MAX_PROBLEM_ERRORS]] if errors is not None else None,
        errors_truncated=True if errors is not None and len(errors) > MAX_PROBLEM_ERRORS else None,
        retryable=definition.retryable,
        trace_id=getattr(request.state, "hk_trace_id", None),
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
    """JSON Pointer (RFC 6901) خطای pydantic؛ خطای کل بدنه رشتهٔ خالی است، نه `/` که کلید خالی را نشان می‌دهد."""
    parts = [str(p) for p in loc]
    if parts and parts[0] in {"body", "query", "path", "header", "cookie"}:
        parts = parts[1:] if parts[0] == "body" else parts
    return "".join("/" + p.replace("~", "~0").replace("/", "~1") for p in parts)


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
    raw = exc.errors()
    if any(err.get("type") == "json_invalid" for err in raw):  # جای خطا شمارهٔ نویسه است، نه فیلدی که فرم نشان دهد
        return problem_response(request, ErrorCode.REQUEST_INVALID)
    errors = [
        FieldError(
            pointer=_pointer(err.get("loc", ())),
            code=_FIELD_CODES.get(err.get("type", ""), ErrorCode.VALIDATION_INVALID),
        )
        for err in raw[: MAX_PROBLEM_ERRORS + 1]  # یکی بیشتر تا build_problem بریده‌شدن را بگوید
    ]
    return problem_response(request, ErrorCode.VALIDATION_FAILED, errors=errors)


async def _on_database(request: Request, exc: Exception) -> JSONResponse:
    """خطای پایگاه داده‌ای که از بیرون UnitOfWork آمده است؛ همان نگاشت، با خطای فیلد و بی متن پیام پایگاه داده."""
    return await _on_problem(request, map_db_error(exc))


async def _on_unexpected(request: Request, exc: Exception) -> JSONResponse:
    # جزئیات فقط در لاگ (با request_id)؛ پاسخ هرگز stack یا متن استثنا ندارد (INV-API-04)
    log.error("unhandled_exception", exc_info=exc, path=request.url.path[:MAX_LOGGED_PATH])
    return problem_response(request, ErrorCode.INTERNAL_UNEXPECTED)


def install_problem_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ProblemError, _on_problem)
    app.add_exception_handler(StarletteHTTPException, _on_http)
    app.add_exception_handler(RequestValidationError, _on_validation)
    for database_exception in (DBAPIError, PoolTimeoutError, psycopg.Error):
        app.add_exception_handler(database_exception, _on_database)
    app.add_exception_handler(Exception, _on_unexpected)
