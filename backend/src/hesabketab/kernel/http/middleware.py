"""middlewareهای kernel (۰۱ §۵-۵، ترتیب ۱).

فاز ۰ فقط `RequestContextMiddleware` را دارد: پذیرش `X-Request-Id` معتبر یا ساخت UUIDv7، bind کردن contextvarهای
structlog و reset آن‌ها در `finally`، و بازگرداندن همان شناسه در پاسخ. استثنای پیش‌بینی‌نشده همین‌جا (نه در
`ServerErrorMiddleware` بیرونی Starlette) به problem+json `core.internal.unexpected` تبدیل می‌شود تا پاسخ ۵۰۰ هم
شناسهٔ درخواست را داشته باشد و هرگز stack trace نداشته باشد (INV-API-04). middlewareهای ۲ تا ۷ (حد بدنه، محدودیت نرخ،
احراز هویت، TenantResolution، سازگاری کلاینت) در فاز ۱ می‌آیند.
"""

from __future__ import annotations

import os
import re
import time
import uuid

import structlog
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.http.problem import problem_response

__all__ = ["REQUEST_ID_HEADER", "RequestContextMiddleware", "uuid7"]

REQUEST_ID_HEADER = "x-request-id"
log = structlog.get_logger("hesabketab.http")
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")


def uuid7() -> uuid.UUID:
    """UUIDv7 (RFC 9562): ۴۸ بیت میلی‌ثانیهٔ یونیکس + بیت‌های تصادفی."""
    millis = time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")
    value = (millis & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76  # version
    value |= ((rand >> 62) & 0xFFF) << 64  # rand_a (۱۲ بیت)
    value |= 0b10 << 62  # variant
    value |= rand & ((1 << 62) - 1)  # rand_b (۶۲ بیت)
    return uuid.UUID(int=value)


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = ""
        for name, value in scope.get("headers", []):
            if name == b"x-request-id":
                incoming = value.decode("latin-1")
                break
        request_id = incoming if _VALID_REQUEST_ID.fullmatch(incoming) else str(uuid7())
        scope.setdefault("state", {})["hk_request_id"] = request_id

        started = False

        async def send_with_id(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        with structlog.contextvars.bound_contextvars(request_id=request_id):
            try:
                await self.app(scope, receive, send_with_id)
            except Exception as exc:
                log.error("unhandled_exception", exc_info=exc, path=scope.get("path"))
                if started:  # بدنه نیمه‌کاره فرستاده شده؛ فقط اتصال بسته می‌شود
                    raise
                response = problem_response(Request(scope), ErrorCode.INTERNAL_UNEXPECTED)
                await response(scope, receive, send_with_id)
