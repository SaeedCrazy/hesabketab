"""لایه‌های ۲ تا ۶ لبهٔ HTTP به ترتیب ۰۱ §۵-۵ (لایهٔ ۷ و ۸ در `route` است، چون سیاست مسیر را لازم دارد).

همه ASGI خالص‌اند، نه `BaseHTTPMiddleware`: پاسخ جریانی (SSE) بافر نمی‌شود و قطع شدن کلاینت کار نیمه‌تمام را لغو نمی‌کند.
هر لایه نتیجه‌اش را در `EdgeState` می‌گذارد و رد کردن همیشه problem+json است.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from abc import ABC, abstractmethod
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from http import HTTPStatus
from ipaddress import IPv4Network, IPv6Network
from typing import Literal, override

import structlog
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from hesabketab.kernel.context import ClientInfo, RequestContext, TenantRef, TenantStatus
from hesabketab.kernel.db.uow import AuditEntry, record_audit_apart
from hesabketab.kernel.http.body import JSON_LIMIT
from hesabketab.kernel.http.credentials import CredentialKind, PresentedCredential, credential_resolver
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.headers import (
    CSRF_COOKIE,
    client_ip,
    cookies,
    header,
    header_bytes,
    is_trusted_peer,
    parse_client,
    presented_secret,
)
from hesabketab.kernel.http.idempotency import REPLAYED_HEADER
from hesabketab.kernel.http.middleware import RequestContextMiddleware, UnhandledErrorMiddleware
from hesabketab.kernel.http.problem import problem_response
from hesabketab.kernel.http.route import policy_of
from hesabketab.kernel.http.settings import HttpSettings, parse_version
from hesabketab.kernel.http.state import ANONYMOUS, EdgeState, edge_of, http_runtime, is_anonymous
from hesabketab.kernel.http.tenancy import normalize_host, tenant_router
from hesabketab.kernel.modules import Plane
from hesabketab.kernel.ratelimit import RateClass, RateKey, enforce, ip_subject

__all__ = ["API_HEADERS", "edge_middleware", "is_tenantless"]

log = structlog.get_logger("hesabketab.http")

_LENGTH_DIGITS = 18  # بیش از این هر سقفی را رد می‌کند و عدد بی‌کران از متن کلاینت ساخته نمی‌شود
MAX_HEADERS = 32 * 1024  # خط درخواست و همهٔ سرآیندها با هم؛ خواندن آن‌ها پیش از هر سقف دیگری است
# مسیرهایی که مستأجر و گواهی ندارند: probeها با IP صدا زده می‌شوند و کاتالوگ‌ها عمومی‌اند
_TENANTLESS_RE = re.compile(
    r"/healthz|/readyz|/api/v1/system/health/(?:live|ready)|/api/v1/meta/(?:errors(?:/[^/]*)?|client-compat|openapi\.json)"
)
_AUTH = "/api/v1/auth/"
# مسیرهای /auth که حدس زدن در آن‌ها سودی ندارد: یا رازی نمی‌سنجند یا امضای کلید دستگاه و توکن ۲۵۶ بیتی تحویل را
# می‌سنجند. سقف معمول مسیر بس است؛ صندوق‌های یک فروشگاه هر ساعت با هم توکن می‌گیرند
_AUTH_WITHOUT_GUESSING = frozenset(
    f"{_AUTH}{name}"
    for name in ("logout", "logout-all", "switch-tenant", "device/challenge", "device/token", "session-handoff")
)
# کاربر واردشده رمز، PIN یا کد می‌دهد: سقف برای هر کاربر یا دستگاه است، نه هر IP، چون همهٔ صندوق‌های یک فروشگاه یک IP
# دارند. هر مسیر دیگر /auth ورود به شمار می‌آید و سقف IP دارد
_AUTH_VERIFYING = frozenset(
    f"{_AUTH}{name}" for name in ("pin-login", "password/change", "totp", "totp/confirm", "recovery-codes")
)
_VERSION_EXEMPT = frozenset({"/api/v1/pos/sync/push"})  # فروش آفلاین صندوق کهنه هم باید برسد (۰۱ §۸)
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_AUDITED_PATH = 500  # نویسه از مسیر درخواست در ردیف ممیزی
_UNKNOWN_CLIENT = ClientInfo(app="unknown", version="0")
# API فقط داده می‌دهد: پاسخش هرگز صفحه نیست و در قاب باز نمی‌شود. CSP برنامه‌های وب را سرور فایل ایستا می‌گذارد (۰۱ §۵-۲۳-۴)
API_HEADERS = {
    "content-security-policy": "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cross-origin-resource-policy": "same-origin",
    "cache-control": "no-store",
}


def is_tenantless(path: str) -> bool:
    return _TENANTLESS_RE.fullmatch(path) is not None


def edge_middleware(settings: HttpSettings, plane: Plane) -> list[Middleware]:
    """زنجیرهٔ کامل، بیرونی‌ترین نخست؛ برای `FastAPI(middleware=…)`. ترتیب همان ۰۱ §۵-۵ است (آزمون `test_edge_order`)."""
    chain = [
        Middleware(RequestContextMiddleware),
        Middleware(ResponseHeadersMiddleware, trusted_proxies=settings.trusted_proxies),
    ]
    if settings.cors_origins:
        chain.append(
            Middleware(
                CORSMiddleware,
                allow_origins=settings.cors_origins,
                allow_credentials=False,  # پوستهٔ بومی توکن Bearer دارد؛ کوکی هیچ‌گاه از مبدأ دیگر پذیرفته نمی‌شود
                allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                allow_headers=[
                    "Authorization", "Content-Type", "Idempotency-Key", "If-Match", "Last-Event-ID", "X-HK-Client",
                    "X-HK-Company", "X-Request-Id",
                ],
                expose_headers=[
                    "ETag", "Location", REPLAYED_HEADER, "RateLimit", "RateLimit-Policy", "Retry-After", "X-Request-Id",
                    "X-HK-Data-As-Of",
                ],
                max_age=600,
            )
        )  # fmt: skip
    return [
        *chain,
        Middleware(UnhandledErrorMiddleware),
        Middleware(BodyLimitMiddleware),
        Middleware(PreAuthRateLimitMiddleware, plane=plane),
        Middleware(AuthenticationMiddleware, plane=plane),
        Middleware(TenantResolutionMiddleware, plane=plane),
        Middleware(ClientCompatibilityMiddleware, minimums=settings.min_client_versions),
    ]


class ResponseHeadersMiddleware:
    """نشانی و برنامهٔ کلاینت را می‌خواند و سرآیندهای امنیتی و محدودیت نرخ را به هر پاسخ، حتی خطا، می‌افزاید."""

    def __init__(self, app: ASGIApp, *, trusted_proxies: Sequence[IPv4Network | IPv6Network]) -> None:
        self.app = app
        self._trusted = trusted_proxies
        self._warned = False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        edge = edge_of(scope)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in (API_HEADERS | edge.headers).items():
                    headers.setdefault(name, value)
            await send(message)

        if header_bytes(scope) > MAX_HEADERS:
            problem = ProblemError(ErrorCode.REQUEST_TOO_LARGE, params={"limit_bytes": MAX_HEADERS})
            await _refuse(problem, scope, receive, send_with_headers)
            return
        self._read_client(scope, edge)
        await self.app(scope, receive, send_with_headers)

    def _read_client(self, scope: Scope, edge: EdgeState) -> None:
        edge.ip = client_ip(scope, self._trusted)
        edge.client = parse_client(header(scope, b"x-hk-client"))
        forwarded = any(name == b"x-forwarded-for" for name, _ in scope["headers"])
        if forwarded and not self._warned and not is_trusted_peer(scope, self._trusted):
            # یا کلاینتی نشانی جعلی می‌فرستد، یا نشانی پراکسی ما در پیکربندی نیست و همهٔ کاربران یک IP دیده می‌شوند
            self._warned = True  # یک بار در هر فرایند: هر کلاینتی می‌تواند این سرآیند را بفرستد
            log.warning("forwarded_header_ignored", peer=edge.ip, setting="HK_HTTP__TRUSTED_PROXIES")


class _Layer(ABC):
    """لایه‌ای که درخواست را می‌پذیرد یا با `ProblemError` رد می‌کند."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            try:
                await self.admit(scope)
            except ProblemError as exc:
                await _refuse(exc, scope, receive, send)
                return
        await self.proceed(scope, receive, send)

    async def proceed(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self.app(scope, receive, send)

    @abstractmethod
    async def admit(self, scope: Scope) -> None: ...


async def _refuse(exc: ProblemError, scope: Scope, receive: Receive, send: Send) -> None:
    response = problem_response(Request(scope), exc.code, params=exc.params, errors=exc.errors, headers=exc.headers)
    await response(scope, receive, send)


class _BodyTooLarge(HTTPException):
    """FastAPI فقط `HTTPException` را هنگام خواندن بدنه بی‌تغییر بالا می‌دهد؛ بقیه را ۴۰۰ می‌کند."""

    def __init__(self) -> None:
        super().__init__(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)


class _Unauthenticated(HTTPException):
    def __init__(self) -> None:
        super().__init__(HTTPStatus.UNAUTHORIZED, headers={"WWW-Authenticate": "Bearer"})


def _body_limit(scope: Scope) -> int:
    """سقف بدنهٔ مسیری که آن را می‌خواند. FastAPI بدنه را پیش از وابستگی‌ها می‌خواند، پس ناشناس همین‌جا ۴۰۱ می‌گیرد و
    بدنه‌اش خوانده نمی‌شود."""
    policy = policy_of(scope.get("endpoint"))
    if policy is None:
        return JSON_LIMIT
    context = edge_of(scope).context
    if not policy.public and context is not None and is_anonymous(context):
        raise _Unauthenticated
    return policy.max_body


def _declared_length(scope: Scope) -> int:
    declared = header(scope, b"content-length") or ""
    return int(declared[:_LENGTH_DIGITS]) if declared.isdecimal() else 0


class BodyLimitMiddleware:
    """لایهٔ ۲. سقف را سیاست مسیر می‌دهد، پس با نخستین خواندن بدنه معلوم می‌شود: `Content-Length` همان‌جا و پیش از خواندن رد
    می‌شود و بدنهٔ chunked هنگام خواندن شمرده می‌شود؛ هیچ‌کدام بیش از سقف بافر نمی‌شود."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit: int | None = None
        received = 0
        exceeded = answered = False

        async def counted() -> Message:
            nonlocal limit, received, exceeded
            if limit is None:
                limit = _body_limit(scope)
                exceeded = _declared_length(scope) > limit
                if exceeded:
                    raise _BodyTooLarge
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                exceeded = True
                raise _BodyTooLarge
            return message

        async def guarded(message: Message) -> None:
            nonlocal answered
            if message["type"] == "http.response.start":
                answered = not exceeded
            if not exceeded or answered:
                await send(message)

        try:
            await self.app(scope, counted, guarded)
        except _BodyTooLarge:  # خواننده‌ای بیرون از FastAPI
            if answered:
                raise
        if exceeded and not answered:
            problem = ProblemError(ErrorCode.REQUEST_TOO_LARGE, params={"limit_bytes": limit})
            await _refuse(problem, scope, receive, send)


class _PlaneLayer(_Layer):
    def __init__(self, app: ASGIApp, *, plane: Plane) -> None:
        super().__init__(app)
        self._plane = plane

    def _needs_tenant(self, scope: Scope) -> bool:
        return self._plane is Plane.DATA and not is_tenantless(scope["path"])


class PreAuthRateLimitMiddleware(_PlaneLayer):
    """لایهٔ ۳: سقف IP پیش از هر کار گران. میزبان همین‌جا شناخته می‌شود، چون میزبان ناشناخته هم سقف دارد (INV-ARCH-14).

    پاسخی که هیچ سقفی آن را نشمرده است (مسیر ناشناخته، ۴۰۱ ناشناس، رد لبه) هنگام برگشت با سقف `read` شمرده می‌شود.
    """

    @override
    async def admit(self, scope: Scope) -> None:
        if is_tenantless(scope["path"]):
            return
        runtime, edge, path = http_runtime(scope), edge_of(scope), scope["path"]
        subject = ip_subject(edge.ip)
        if (
            path.startswith(_AUTH)
            and path not in _AUTH_WITHOUT_GUESSING | _AUTH_VERIFYING
            and scope["method"] not in _SAFE_METHODS
        ):
            edge.limited(await enforce(runtime.limiter, RateKey(RateClass.AUTH_LOGIN, subject), runtime.policies))
        if not self._needs_tenant(scope):
            return
        host = normalize_host(header(scope, b"host") or "")
        edge.tenant = await (runtime.tenant_router or tenant_router.get()).by_host(host) if host else None
        if edge.tenant is None:
            await enforce(runtime.limiter, RateKey(RateClass.UNKNOWN_HOST, subject), runtime.policies)
            edge.counted = True

    @override
    async def proceed(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or is_tenantless(scope["path"]):
            await self.app(scope, receive, send)
            return
        edge = edge_of(scope)
        refused: ProblemError | None = None

        async def counted(message: Message) -> None:
            nonlocal refused
            if message["type"] == "http.response.start" and not edge.counted:
                refused = await _count_unlimited(scope, edge)
            if refused is None:
                await send(message)

        await self.app(scope, receive, counted)
        if refused is not None:
            await _refuse(refused, scope, receive, send)


async def _count_unlimited(scope: Scope, edge: EdgeState) -> ProblemError | None:
    runtime = http_runtime(scope)
    principal = edge.seed.principal.id if edge.seed is not None else None
    tenant_id = edge.tenant.tenant_id if edge.tenant is not None else None
    key = RateKey(RateClass.READ, str(principal or ip_subject(edge.ip)), tenant_id)
    edge.counted = True
    try:
        edge.limited(await enforce(runtime.limiter, key, runtime.policies))
    except ProblemError as exc:
        return exc
    return None


class _CredentialGuard:
    """پیش از جست‌وجوی گواهی: IPای که سقف گواهی نادرستش پر است تا پایان مهلت جست‌وجوی تازه نمی‌سازد.

    گواهی‌ای که همین فرایند درستش دیده است از این سد می‌گذرد: پشت یک NAT، دستگاهی با گواهی کهنه نباید بقیه را بیرون کند.
    حالت در حافظهٔ فرایند و کران‌دار است؛ شمارندهٔ مشترک خود سقف است.
    """

    _MAX_ENTRIES = 10_000

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._blocked: OrderedDict[str, float] = OrderedDict()
        self._known: OrderedDict[bytes, None] = OrderedDict()

    def wait(self, subject: str, secret: str) -> int:
        """ثانیه تا پایان مهلت؛ صفر یعنی گواهی باید سنجیده شود."""
        left = self._blocked.get(subject, 0.0) - self._clock()
        return 0 if left <= 0 or _fingerprint(secret) in self._known else int(left) + 1

    def accept(self, secret: str) -> None:
        self._keep(self._known, _fingerprint(secret), None)

    def reject(self, secret: str) -> None:
        self._known.pop(_fingerprint(secret), None)

    def block(self, subject: str, seconds: int) -> None:
        self._keep(self._blocked, subject, self._clock() + seconds)

    def _keep[K, V](self, entries: OrderedDict[K, V], key: K, value: V) -> None:
        entries[key] = value
        entries.move_to_end(key)
        if len(entries) > self._MAX_ENTRIES:
            entries.popitem(last=False)


def _fingerprint(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()


class AuthenticationMiddleware(_PlaneLayer):
    """لایهٔ ۴: گواهی ← کنشگر. گواهی نادرست درخواست را ناشناس می‌کند و ۴۰۱ را مسیر می‌دهد، چون فقط مسیر می‌داند عمومی است
    (ورود با کوکی کهنه باید کار کند). گواهی نادرست برای هر IP سقف دارد."""

    def __init__(self, app: ASGIApp, *, plane: Plane) -> None:
        super().__init__(app, plane=plane)
        self._guard = _CredentialGuard()

    @override
    async def admit(self, scope: Scope) -> None:
        edge = edge_of(scope)
        if is_tenantless(scope["path"]) or (self._plane is Plane.DATA and edge.tenant is None):
            return  # میزبان ناشناخته هیچ جست‌وجویی در پایگاه داده نمی‌سازد
        presented = presented_secret(scope)
        if presented is not None:
            await self._resolve(scope, edge, *presented)
        if scope["path"] in _AUTH_VERIFYING and scope["method"] not in _SAFE_METHODS:
            await _limit_guessing(scope, edge)

    async def _resolve(self, scope: Scope, edge: EdgeState, kind: CredentialKind, secret: str) -> None:
        runtime, subject = http_runtime(scope), ip_subject(edge.ip)
        if wait := self._guard.wait(subject, secret):
            raise ProblemError(ErrorCode.RATE_LIMIT_EXCEEDED, headers={"Retry-After": str(wait)})
        credential = PresentedCredential(
            kind=kind, secret=secret, tenant=edge.tenant, ip=edge.ip, user_agent=header(scope, b"user-agent")
        )
        resolver = runtime.credential_resolver or credential_resolver.get()
        edge.seed = await resolver.resolve(credential, edge.client or _UNKNOWN_CLIENT)
        if edge.seed is None:
            self._guard.reject(secret)
            try:
                await enforce(runtime.limiter, RateKey(RateClass.CREDENTIAL_FAILED, subject), runtime.policies)
            except ProblemError as exc:
                self._guard.block(subject, int((exc.headers or {}).get("Retry-After", "1")))
                edge.counted = True
                raise
            return
        self._guard.accept(secret)
        if kind == "cookie" and scope["method"] not in _SAFE_METHODS:
            _check_csrf(scope)


async def _limit_guessing(scope: Scope, edge: EdgeState) -> None:
    """رمز، PIN یا کد کاربر واردشده؛ درخواست ناشناس در همین مسیرها مثل ورود برای هر IP شمرده می‌شود."""
    runtime = http_runtime(scope)
    owner = (edge.seed.principal.id or edge.seed.session_id) if edge.seed is not None else None
    key = (
        RateKey(RateClass.AUTH_VERIFY, str(owner))
        if owner is not None
        else RateKey(RateClass.AUTH_LOGIN, ip_subject(edge.ip))
    )
    edge.counted = True
    edge.limited(await enforce(runtime.limiter, key, runtime.policies))


def _check_csrf(scope: Scope) -> None:
    """double-submit: مبدأ دیگر کوکی را می‌فرستاند ولی نمی‌تواند آن را بخواند و در سرآیند بگذارد (INV-SEC-05)."""
    expected = cookies(scope).get(CSRF_COOKIE, "")
    given = header(scope, b"x-hk-csrf") or ""
    if not expected or not secrets.compare_digest(expected.encode("latin-1"), given.encode("latin-1")):
        raise ProblemError(ErrorCode.AUTH_CSRF_FAILED)


class TenantResolutionMiddleware(_PlaneLayer):
    """لایهٔ ۵: زمینهٔ درخواست را می‌سازد. کنشگر مستأجر دیگر ۴۰۴ می‌گیرد، پس وجود مستأجر لو نمی‌رود (INV-API-12)."""

    @override
    async def admit(self, scope: Scope) -> None:
        edge = edge_of(scope)
        seed = edge.seed
        tenant = _serving_tenant(edge.tenant, seed.tenant_id if seed else None) if self._needs_tenant(scope) else None
        member = seed is None or seed.tenant_id is not None
        locale = seed.locale if seed is not None and seed.locale is not None else "fa-IR"
        edge.context = RequestContext(
            request_id=scope["state"]["hk_request_id"],
            tenant=tenant if member else None,
            principal=seed.principal if seed else ANONYMOUS,
            session_id=seed.session_id if seed else None,
            impersonation=seed.impersonation if seed else None,
            ip=edge.ip,
            user_agent=header(scope, b"user-agent"),
            locale=locale,
            mfa_at=seed.mfa_at if seed else None,
            mfa_pending=seed.mfa_pending if seed else False,
            api_key_permissions=seed.api_key_permissions if seed else None,
            client=edge.client,
        )

    @override
    async def proceed(self, scope: Scope, receive: Receive, send: Send) -> None:
        context = edge_of(scope).context if scope["type"] == "http" else None
        tenant_id = str(context.tenant.tenant_id) if context is not None and context.tenant is not None else None
        with structlog.contextvars.bound_contextvars(tenant_id=tenant_id):
            if context is not None and context.impersonation is not None:
                await _audited(self.app, context, scope, receive, send)
            else:
                await self.app(scope, receive, send)


async def _audited(app: ASGIApp, context: RequestContext, scope: Scope, receive: Receive, send: Send) -> None:
    """هر درخواست جلسهٔ پشتیبانی یک ردیف ممیزی دارد: روش، مسیر و وضعیت (INV-IMP-05). ردیف پیش از نخستین بایت پاسخ
    نوشته می‌شود؛ اگر نوشته نشود پشتیبان پاسخ را هم نمی‌بیند. رشتهٔ پرس‌وجو نمی‌آید، چون متن جست‌وجو دادهٔ شخصی است.

    درخواستی که شاید چیزی را عوض کند یک ردیف پیش از خود کار هم دارد. وقتی آن نوشته نشود کار آغاز نمی‌شود؛ ردیف نتیجه
    پس از commit است و شکستش دیگر نمی‌تواند بگوید «ذخیره نشد»."""
    changes = scope["method"] not in _SAFE_METHODS
    if changes:
        try:
            await record_audit_apart(context, [_support_entry(context, scope, None)])
        except Exception as exc:  # noqa: BLE001 — کاری که ردش نمی‌ماند انجام نمی‌شود
            await _refuse(_unrecorded(exc, scope), scope, receive, send)
            return
    recorded = False
    refused: ProblemError | None = None

    async def record(status: int) -> None:
        nonlocal recorded, refused
        recorded = True
        try:
            await record_audit_apart(context, [_support_entry(context, scope, status)])
        except Exception as exc:  # noqa: BLE001 — پاسخ ثبت‌نشده فرستاده نمی‌شود، مگر کار انجام شده باشد
            problem = _unrecorded(exc, scope)
            refused = None if changes else problem

    async def guarded(message: Message) -> None:
        if message["type"] == "http.response.start" and not recorded:
            await record(message["status"])
        if refused is None:
            await send(message)

    try:
        await app(scope, receive, guarded)
    except Exception:
        if not recorded:
            await record(HTTPStatus.INTERNAL_SERVER_ERROR)
        raise
    if refused is not None:
        await _refuse(refused, scope, receive, send)


def _unrecorded(exc: Exception, scope: Scope) -> ProblemError:
    log.error("support_request_not_audited", reason=type(exc).__name__, path=scope["path"], exc_info=exc)
    return exc if isinstance(exc, ProblemError) else ProblemError(ErrorCode.INTERNAL_INVARIANT)


def _support_entry(context: RequestContext, scope: Scope, status: int | None) -> AuditEntry:
    """`status=None`: ردیف پیش از کار؛ هنوز نتیجه‌ای نیست."""
    denied = status in {HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN}
    outcome: Literal["denied", "failed", "success"] = "denied" if denied else "success"
    if status is not None and status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        outcome = "failed"
    session = context.impersonation
    details = {"method": scope["method"], "path": scope["path"][:_AUDITED_PATH]}
    return AuditEntry(
        action="core.impersonation.request" if status is not None else "core.impersonation.change_attempt",
        outcome=outcome,
        resource_type="core.impersonation_session",
        resource_id=session.session_id if session is not None else None,
        details=details if status is None else details | {"status": status},
    )


def _serving_tenant(tenant: TenantRef | None, principal_tenant: object) -> TenantRef:
    if tenant is None or (principal_tenant is not None and principal_tenant != tenant.tenant_id):
        raise ProblemError(ErrorCode.TENANT_NOT_FOUND)
    if tenant.status is TenantStatus.PROVISIONING:
        raise ProblemError(ErrorCode.TENANT_PROVISIONING, headers={"Retry-After": "5"})
    if tenant.status is TenantStatus.ARCHIVED:
        raise ProblemError(ErrorCode.TENANT_ARCHIVED)
    return tenant


class ClientCompatibilityMiddleware(_Layer):
    """لایهٔ ۶: برنامه‌ای که از کمینهٔ نسخه کهنه‌تر است ۴۲۶ می‌گیرد. درخواست بی `X-HK-Client` برنامهٔ ما نیست."""

    def __init__(self, app: ASGIApp, *, minimums: Mapping[str, str]) -> None:
        super().__init__(app)
        self._minimums = minimums

    @override
    async def admit(self, scope: Scope) -> None:
        client, minimums = edge_of(scope).client, self._minimums
        if client is None or is_tenantless(scope["path"]) or scope["path"] in _VERSION_EXEMPT:
            return
        minimum = minimums.get(f"{client.app}/{client.flavor}") or minimums.get(client.app)
        if minimum is not None and (parse_version(client.version) or ()) < (parse_version(minimum) or ()):
            raise ProblemError(ErrorCode.CLIENT_UPGRADE_REQUIRED, params={"minimum_version": minimum})
