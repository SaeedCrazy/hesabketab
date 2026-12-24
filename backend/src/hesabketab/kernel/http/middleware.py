"""middlewareهای kernel (۰۱ §۵-۵، ترتیب ۱).

`RequestContextMiddleware`: پذیرش `X-Request-Id` معتبر یا ساخت UUIDv7، و trace id از `traceparent` معتبر (W3C Trace
Context) یا ساختن آن؛ bind کردن هر دو در contextvarهای structlog و reset آن‌ها در `finally` (INV-TEN-08)، و بازگرداندن
شناسهٔ درخواست در پاسخ. trace id در لاگ و در `trace_id` هر problem می‌آید. استثنای پیش‌بینی‌نشده همین‌جا (نه در
`ServerErrorMiddleware` بیرونی Starlette) به problem+json `core.internal.unexpected` تبدیل می‌شود تا پاسخ ۵۰۰ هم
شناسهٔ درخواست را داشته باشد و هرگز stack trace نداشته باشد (INV-API-04).
"""

from __future__ import annotations

import re
import secrets

import structlog
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.http.problem import MAX_LOGGED_PATH, problem_response
from hesabketab.kernel.ids import uuid7

__all__ = ["REQUEST_ID_HEADER", "RequestContextMiddleware", "UnhandledErrorMiddleware"]

REQUEST_ID_HEADER = "x-request-id"
log = structlog.get_logger("hesabketab.http")
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{7,127}$")
# نسخهٔ 00 دقیقاً چهار بخش دارد؛ نسخهٔ بعدی می‌تواند بخش بیشتر داشته باشد و ff نسخه نیست. شناسهٔ تمام‌صفر نامعتبر است
_TRACEPARENT = re.compile(
    r"(?!ff)(?!00-.{52}-.)[0-9a-f]{2}-(?!0{32})([0-9a-f]{32})-(?!0{16})[0-9a-f]{16}-[0-9a-f]{2}(?:-.*)?"
)


def _header(scope: Scope, name: bytes) -> str:
    return next((value.decode("latin-1") for key, value in scope.get("headers", []) if key == name), "")


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = _header(scope, b"x-request-id")
        request_id = incoming if _VALID_REQUEST_ID.fullmatch(incoming) else str(uuid7())
        trace = _TRACEPARENT.fullmatch(_header(scope, b"traceparent"))
        trace_id = trace[1] if trace else secrets.token_hex(16)
        scope.setdefault("state", {}).update(hk_request_id=request_id, hk_trace_id=trace_id)

        async def send_with_id(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)[REQUEST_ID_HEADER] = request_id
            await send(message)

        with structlog.contextvars.bound_contextvars(request_id=request_id, trace_id=trace_id):
            await _answer_errors(self.app, scope, receive, send_with_id)


class UnhandledErrorMiddleware:
    """همان پاسخ ۵۰۰، ولی درون لایهٔ سرآیندهای امنیتی و CORS: مرورگر پاسخ بی CORS را به برنامه نشان نمی‌دهد و پاسخ خطا هم
    مثل هر پاسخ دیگر نباید در حافظهٔ میانی بماند."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        await _answer_errors(self.app, scope, receive, send)


async def _answer_errors(app: ASGIApp, scope: Scope, receive: Receive, send: Send) -> None:
    started = False

    async def watched(message: Message) -> None:
        nonlocal started
        started = started or message["type"] == "http.response.start"
        await send(message)

    try:
        await app(scope, receive, watched)
    except Exception as exc:
        state = scope["state"]
        if not state.get("hk_error_logged"):  # همان استثنا از لایهٔ درونی هم می‌گذرد
            state["hk_error_logged"] = True
            log.error("unhandled_exception", exc_info=exc, path=scope.get("path", "")[:MAX_LOGGED_PATH])
        if started:  # بدنه نیمه‌کاره فرستاده شده؛ فقط اتصال بسته می‌شود
            raise
        await problem_response(Request(scope), ErrorCode.INTERNAL_UNEXPECTED)(scope, receive, watched)
