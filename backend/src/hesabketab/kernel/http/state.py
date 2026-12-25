"""حالت درخواست در لبهٔ HTTP: آنچه middlewareها یکی‌یکی می‌سازند و مسیر می‌خواند.

همه در `scope["state"]` است، نه در متغیر سراسری؛ پس میان دو درخواست هم‌زمان چیزی نشت نمی‌کند (INV-TEN-08).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import cast

from starlette.requests import Request
from starlette.types import Scope

from hesabketab.kernel.context import ClientInfo, Principal, RequestContext, TenantRef
from hesabketab.kernel.http.credentials import CredentialResolver, RequestContextSeed
from hesabketab.kernel.http.settings import HttpSettings
from hesabketab.kernel.http.tenancy import TenantRouter
from hesabketab.kernel.modules import Plane
from hesabketab.kernel.ratelimit import RateClass, RateHeaders, RateLimiter, RatePolicy, ValkeyRateLimiter

__all__ = [
    "ANONYMOUS",
    "EdgeState",
    "HttpRuntime",
    "edge_of",
    "host_tenant",
    "http_runtime",
    "is_anonymous",
    "request_context",
]

# کنشگر درخواست بی گواهی معتبر. عمداً `system` نیست: هیچ بررسی «کنشگر سامانه است» نباید درخواست ناشناس را بپذیرد.
ANONYMOUS = Principal(kind="anonymous", user_id=None)


@dataclass(frozen=True, slots=True)
class HttpRuntime:
    """وابستگی‌های زمان اجرای لبه؛ lifespan در `app.state.hk_http` می‌گذارد."""

    plane: Plane
    settings: HttpSettings
    limiter: RateLimiter
    policies: Mapping[RateClass, Sequence[RatePolicy]]
    tenant_router: TenantRouter | None  # None: درگاه `tenant_router` (ماژول core)
    credential_resolver: CredentialResolver | None  # None: درگاه `credential_resolver`
    cursor_key: bytes = field(repr=False)
    digest_key: bytes = field(repr=False)  # کلید HMAC درهم‌ساز درخواست‌های idempotent
    valkey: ValkeyRateLimiter | None = None  # برای آمادگی؛ None یعنی پیکربندی نشده است


@dataclass(slots=True)
class EdgeState:
    """`tenant` مستأجر میزبان است؛ مستأجر زمینه (`context.tenant`) برای کاربری که عضو آن نیست None است."""

    ip: str | None = None
    client: ClientInfo | None = None
    tenant: TenantRef | None = None
    seed: RequestContextSeed | None = None  # None: ناشناس یا گواهی نادرست
    context: RequestContext | None = None
    headers: dict[str, str] = field(default_factory=dict)  # به هر پاسخ این درخواست افزوده می‌شود، حتی خطا
    counted: bool = False  # آیا سقفی این درخواست را شمرده است؟ پاسخ ناشمرده را لبه خودش می‌شمارد
    _remaining: int | None = None

    def limited(self, headers: RateHeaders) -> None:
        """سرآیند تنگ‌ترین سقفی که این درخواست از آن گذشته است به پاسخ می‌رسد."""
        self.counted = True
        if self._remaining is None or headers.remaining < self._remaining:
            self._remaining = headers.remaining
            self.headers.update(headers)


def edge_of(scope: Scope) -> EdgeState:
    state = scope.setdefault("state", {})
    if "hk_edge" not in state:
        state["hk_edge"] = EdgeState()
    return cast("EdgeState", state["hk_edge"])


def http_runtime(scope: Scope) -> HttpRuntime:
    runtime = getattr(scope["app"].state, "hk_http", None)
    if runtime is None:
        raise RuntimeError("the HTTP runtime is missing: the application lifespan has not run")
    return cast("HttpRuntime", runtime)


def request_context(request: Request) -> RequestContext:
    context = edge_of(request.scope).context
    if context is None:
        raise RuntimeError("no request context: the edge middlewares are not installed on this application")
    return context


def host_tenant(request: Request) -> TenantRef | None:
    """مستأجر میزبان، حتی وقتی نشست کاربر عضو فعال آن نیست (ورود، پذیرش دعوت، تغییر مستأجر)."""
    return edge_of(request.scope).tenant


def is_anonymous(context: RequestContext) -> bool:
    """جلسهٔ پشتیبانی که به‌جای هیچ عضوی نیست هم کاربر ندارد، ولی گواهی معتبر دارد."""
    return context.principal.kind == "anonymous" and context.impersonation is None
