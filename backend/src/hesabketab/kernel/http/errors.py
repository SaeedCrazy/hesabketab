"""کاتالوگ خطای kernel (فضای نام `core.`؛ R-ERR، ۰۱ §۵-۲۲-۲).

در فاز ۱ این کاتالوگ به `kernel/errors.yaml` (`module: core`) منتقل و `ErrorCode` از آن تولید می‌شود (codegen و
`hk lint errors`). فاز ۰ همان شکل خروجی تولیدشده را دستی نگه می‌دارد و فقط کدهایی را دارد که اسکلت صادر می‌کند. کاتالوگ
فقط‌افزودنی است (INV-API-05): هیچ کدی حذف یا بازتعریف نمی‌شود.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

__all__ = ["CATALOG", "CODE_RE", "Category", "ErrorCode", "ErrorDef"]

CODE_RE = re.compile(r"^[a-z]+(\.[a-z0-9_]+){2,3}$")

Category = Literal[
    "validation", "conflict", "not_found", "auth", "forbidden", "rule", "integration", "rate_limit", "unavailable",
    "internal",
]  # fmt: skip


class ErrorCode(StrEnum):
    INTERNAL_UNEXPECTED = "core.internal.unexpected"
    RESOURCE_NOT_FOUND = "core.resource.not_found"
    REQUEST_INVALID = "core.request.invalid"
    REQUEST_METHOD_NOT_ALLOWED = "core.request.method_not_allowed"
    REQUEST_TOO_LARGE = "core.request.too_large"
    REQUEST_CONFLICT = "core.request.conflict"
    REQUEST_UNSUPPORTED_MEDIA_TYPE = "core.request.unsupported_media_type"
    AUTH_UNAUTHENTICATED = "core.auth.unauthenticated"
    AUTH_FORBIDDEN = "core.auth.forbidden"
    CONCURRENCY_STALE = "core.concurrency.stale"
    RATE_LIMIT_EXCEEDED = "core.rate_limit.exceeded"
    VALIDATION_FAILED = "core.validation.failed"
    DB_UNAVAILABLE = "core.db.unavailable"
    SERVICE_NOT_READY = "core.service.not_ready"
    SERVICE_UNAVAILABLE = "core.service.unavailable"


@dataclass(frozen=True, slots=True)
class ErrorDef:
    code: ErrorCode
    status: int
    category: Category
    retryable: bool
    title_fa: str
    title_en: str
    detail_fa: str
    detail_en: str
    since: str = "2026.11.0"

    def title(self, lang: str) -> str:
        return self.title_en if lang == "en" else self.title_fa

    def detail(self, lang: str) -> str:
        return self.detail_en if lang == "en" else self.detail_fa


_DEFS: tuple[ErrorDef, ...] = (
    ErrorDef(
        code=ErrorCode.INTERNAL_UNEXPECTED,
        status=500,
        category="internal",
        retryable=False,
        title_fa="خطای پیش‌بینی‌نشده",
        title_en="Unexpected error",
        detail_fa="درخواست به‌خاطر خطای داخلی انجام نشد. شناسهٔ درخواست را به پشتیبانی بدهید.",
        detail_en="The request failed because of an internal error. Quote the request id to support.",
    ),
    ErrorDef(
        code=ErrorCode.RESOURCE_NOT_FOUND,
        status=404,
        category="not_found",
        retryable=False,
        title_fa="پیدا نشد",
        title_en="Not found",
        detail_fa="منبع خواسته‌شده وجود ندارد یا در دسترس شما نیست.",
        detail_en="The requested resource does not exist or is not visible to you.",
    ),
    ErrorDef(
        code=ErrorCode.REQUEST_INVALID,
        status=400,
        category="validation",
        retryable=False,
        title_fa="درخواست نامعتبر",
        title_en="Invalid request",
        detail_fa="شکل درخواست درست نیست.",
        detail_en="The request is malformed.",
    ),
    ErrorDef(
        code=ErrorCode.REQUEST_METHOD_NOT_ALLOWED,
        status=405,
        category="validation",
        retryable=False,
        title_fa="روش مجاز نیست",
        title_en="Method not allowed",
        detail_fa="این مسیر از روش HTTP درخواست پشتیبانی نمی‌کند.",
        detail_en="This path does not support the request's HTTP method.",
    ),
    ErrorDef(
        code=ErrorCode.REQUEST_TOO_LARGE,
        status=413,
        category="validation",
        retryable=False,
        title_fa="درخواست بیش از حد بزرگ است",
        title_en="Request too large",
        detail_fa="اندازهٔ بدنهٔ درخواست از سقف مجاز بیشتر است.",
        detail_en="The request body exceeds the allowed size.",
    ),
    ErrorDef(
        code=ErrorCode.VALIDATION_FAILED,
        status=422,
        category="validation",
        retryable=False,
        title_fa="داده نامعتبر است",
        title_en="Validation failed",
        detail_fa="یک یا چند فیلد درخواست نامعتبر است؛ جزئیات در errors آمده است.",
        detail_en="One or more request fields are invalid; see errors.",
    ),
    ErrorDef(
        code=ErrorCode.DB_UNAVAILABLE,
        status=503,
        category="unavailable",
        retryable=True,
        title_fa="پایگاه داده در دسترس نیست",
        title_en="Database unavailable",
        detail_fa="اتصال به پایگاه داده برقرار نشد. کمی بعد با همان کلید idempotency دوباره تلاش کنید.",
        detail_en="The database could not be reached. Retry later with the same idempotency key.",
    ),
    ErrorDef(
        code=ErrorCode.SERVICE_NOT_READY,
        status=503,
        category="unavailable",
        retryable=True,
        title_fa="سرویس آماده نیست",
        title_en="Service not ready",
        detail_fa="سرویس هنوز آمادهٔ پذیرش درخواست نیست؛ وضعیت هر بررسی در params.checks آمده است.",
        detail_en="The service is not ready to accept requests; see params.checks.",
    ),
    ErrorDef(
        code=ErrorCode.AUTH_UNAUTHENTICATED,
        status=401,
        category="auth",
        retryable=False,
        title_fa="ورود لازم است",
        title_en="Authentication required",
        detail_fa="هویت شما تأیید نشد. وارد شوید و دوباره تلاش کنید.",
        detail_en="Your identity could not be verified. Sign in and try again.",
    ),
    ErrorDef(
        code=ErrorCode.AUTH_FORBIDDEN,
        status=403,
        category="forbidden",
        retryable=False,
        title_fa="دسترسی ندارید",
        title_en="Forbidden",
        detail_fa="اجازهٔ انجام این کار را ندارید.",
        detail_en="You do not have permission to do this.",
    ),
    ErrorDef(
        code=ErrorCode.REQUEST_CONFLICT,
        status=409,
        category="conflict",
        retryable=False,
        title_fa="تداخل با وضعیت فعلی",
        title_en="Conflict",
        detail_fa="درخواست با وضعیت فعلی منبع سازگار نیست.",
        detail_en="The request conflicts with the current state of the resource.",
    ),
    ErrorDef(
        code=ErrorCode.CONCURRENCY_STALE,
        status=412,
        category="conflict",
        retryable=False,
        title_fa="نسخهٔ شما قدیمی است",
        title_en="Stale version",
        detail_fa="این منبع پس از خواندن شما تغییر کرده است. دوباره بخوانید و تغییر را تکرار کنید.",
        detail_en="The resource changed after you read it. Reload it and apply the change again.",
    ),
    ErrorDef(
        code=ErrorCode.REQUEST_UNSUPPORTED_MEDIA_TYPE,
        status=415,
        category="validation",
        retryable=False,
        title_fa="نوع محتوا پشتیبانی نمی‌شود",
        title_en="Unsupported media type",
        detail_fa="سرآیند Content-Type این درخواست برای این مسیر پذیرفته نیست.",
        detail_en="This path does not accept the request's Content-Type.",
    ),
    ErrorDef(
        code=ErrorCode.RATE_LIMIT_EXCEEDED,
        status=429,
        category="rate_limit",
        retryable=True,
        title_fa="تعداد درخواست بیش از حد است",
        title_en="Too many requests",
        detail_fa="تعداد درخواست‌ها از سقف مجاز گذشت. پس از زمان Retry-After دوباره تلاش کنید.",
        detail_en="Too many requests. Retry after the Retry-After interval.",
    ),
    ErrorDef(
        code=ErrorCode.SERVICE_UNAVAILABLE,
        status=503,
        category="unavailable",
        retryable=True,
        title_fa="سرویس موقتاً در دسترس نیست",
        title_en="Service unavailable",
        detail_fa="سرویس موقتاً پاسخ‌گو نیست. کمی بعد دوباره تلاش کنید.",
        detail_en="The service is temporarily unavailable. Retry later.",
    ),
)

CATALOG: Mapping[ErrorCode, ErrorDef] = {d.code: d for d in _DEFS}
