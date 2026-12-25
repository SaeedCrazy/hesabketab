"""`hk_route`: هر مسیر محصول از همین دکوراتور می‌گذرد (۰۱ §۵-۵ لایه‌های ۷ و ۸؛ برنامهٔ فاز ۱ §S02).

```python
@router.post("/core/companies", operation_id="core_company_create", status_code=201)
@hk_route(permission="core.company.manage", tx=TxMode.WRITE)
async def create_company(body: CompanyIn, uow: Uow, svc: ...) -> CompanyOut: ...
```

پیش از سنجش بدنه با Pydantic: ۴۰۱، مستأجر، سقف نرخ، نوع محتوا و شکل کلید idempotency. سپس در **یک** تراکنش: مجوز کلی،
ردیف idempotency، handler و پاسخ. کل این تراکنش با برخورد سریالی تکرار می‌شود؛ پس handler هیچ اثر بیرونی مستقیم ندارد.
handler بی پارامتر `uow` هم مجاز است (SSE، کاتالوگ): مجوزش در تراکنش کوتاه جدا سنجیده می‌شود. کار گران پیش از تراکنش
(درهم‌ساز بدنهٔ بزرگ، خواندن بدنهٔ خام) هم پس از همین سنجش کوتاه مجوز می‌آید و هیچ اتصالی را نگه نمی‌دارد.
"""

from __future__ import annotations

import asyncio
import inspect
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Hashable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from email.message import Message
from enum import StrEnum
from functools import lru_cache, partial, wraps
from http import HTTPStatus
from typing import Annotated, Any, Final, cast
from weakref import WeakValueDictionary

from fastapi import Depends, Request
from fastapi.dependencies.utils import get_flat_dependant
from fastapi.routing import APIRoute
from pydantic import BaseModel, TypeAdapter, ValidationError
from sqlalchemy import text
from starlette.responses import Response

from hesabketab.kernel.context import Isolation, RequestContext, TxMode, WriteScope
from hesabketab.kernel.db.retry import run_with_retry
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.authorizer import current_authorizer
from hesabketab.kernel.http.body import BULK_LIMIT, JSON_LIMIT, SpooledBody
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.etag import etag
from hesabketab.kernel.http.idempotency import (
    IDEMPOTENCY_KEY_RE,
    MAX_BULK_NODES,
    MAX_JSON_NODES,
    BusyIdempotencyKeyError,
    IdempotentRequest,
    expiry_for,
    is_secret_name,
    principal_key,
    request_digest,
    run_idempotent,
)
from hesabketab.kernel.http.state import edge_of, http_runtime, is_anonymous, request_context
from hesabketab.kernel.modules import Plane
from hesabketab.kernel.ratelimit import RateClass, RateKey, enforce, ip_subject
from hesabketab.kernel.time.clock import utc_iso

__all__ = ["Idem", "RateClass", "RoutePolicy", "Uow", "hk_route", "policy_of", "resource_type_of", "route_name"]

DATA_AS_OF_HEADER = "X-HK-Data-As-Of"
_POLICY: Final = "__hk_route__"
_GATE: Final = "hk_request"
_QUERY_NAMES: Final = "hk_query_names"
_UNSAFE = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# درخواست تکراری هم‌زمان تا این مدت منتظر پاسخ درخواست اول می‌ماند (۰۱ §۵-۸)، بیرون از تراکنش و بی اتصال پایگاه داده
_BUSY_KEY_WAIT_S = 10.0
_BUSY_KEY_PAUSE_S = (0.05, 0.5)
_INLINE_DIGEST = 64 * 1024  # بدنهٔ بزرگ‌تر پس از سنجش مجوز و در thread درهم‌سازی می‌شود تا حلقهٔ رویداد نایستد
_AS_OF = text("SELECT CASE WHEN pg_is_in_recovery() THEN pg_last_xact_replay_timestamp() ELSE now() END")

type Handler = Callable[..., Awaitable[Any]]


class Idem(StrEnum):
    OPTIONAL = "optional"  # کلید اگر آمده باشد رعایت می‌شود
    REQUIRED = "required"  # نبود کلید ۴۲۸ است
    NONE = "none"  # مسیر کلید را نمی‌شناسد و هیچ اثری از بدنه در پایگاه داده نمی‌ماند (تعیین رمز یا PIN)


@dataclass(frozen=True, slots=True)
class RoutePolicy:
    """سیاست اعلام‌شدهٔ یک مسیر؛ OpenAPI، کلاینت TypeScript و `hk lint routes` از همین می‌خوانند."""

    permission: str | None
    tx: TxMode
    idempotency: Idem
    money_moving: bool
    rate_class: RateClass
    isolation: Isolation
    allow_in_read_only_tenant: bool
    returns_secret: bool
    public: bool
    personal: bool
    retry_safe: bool
    replay_fields: frozenset[str]
    raw_body: int | None

    @property
    def keyed(self) -> bool:
        """آیا `Idempotency-Key` در این مسیر معنا دارد؟ مسیر عمومی صاحب کلید ندارد و خواندن اثری ندارد."""
        return self.tx is TxMode.WRITE and not self.public and self.idempotency is not Idem.NONE

    @property
    def max_body(self) -> int:
        """سقف بدنه به بایت؛ لبه آن را هنگام خواندن اعمال می‌کند."""
        if self.raw_body is not None:
            return self.raw_body
        return BULK_LIMIT if self.rate_class is RateClass.BULK else JSON_LIMIT


class _PendingUow:
    """نشانهٔ پارامتر `Uow`؛ هر تلاش `UnitOfWork` تازهٔ خودش را جای آن می‌گذارد."""


_PENDING = _PendingUow()


async def _pending_uow() -> _PendingUow:
    return _PENDING


Uow = Annotated[UnitOfWork, Depends(_pending_uow)]


def hk_route[F: Handler](
    *,
    permission: str | None,
    tx: TxMode,
    idempotency: Idem = Idem.OPTIONAL,
    money_moving: bool = False,
    rate_class: RateClass = RateClass.WRITE,
    isolation: Isolation = Isolation.READ_COMMITTED,
    allow_in_read_only_tenant: bool = False,
    returns_secret: bool = False,
    public: bool = False,
    personal: bool = False,
    retry_safe: bool = True,
    replay_fields: Collection[str] = (),
    raw_body: int | None = None,
) -> Callable[[F], F]:
    """سیاست مسیر را اعلام و اجرا می‌کند. زیر `@router.<method>(...)` نوشته می‌شود.

    - `permission=None`: هر کاربر واردشده (مثل `/me`)؛ دسترسی به شیء را خود سرویس می‌سنجد.
    - `money_moving=True` یعنی کلید idempotency اجباری است (INV-API-01).
    - `rate_class` پیش‌فرض برای تراکنش READ و REPORT خودش به `read` و `report` می‌رود.
    - `allow_in_read_only_tenant=True` فقط برای مسیری که در `core.tenant_write_allowlist` ردیف `route` دارد.
    - `returns_secret=True`: پاسخ راز یک‌بارنمایش دارد. برای بازپخش فقط `id`، `row_version` و فیلدهای `replay_fields`
      ذخیره می‌شود (INV-SEC-07)؛ فیلدی که نامش نیامده در پاسخ تکراری هم نیست.
    - `public=True`: بی احراز هویت.
    - `personal=True`: دربارهٔ خود شخص و نشست اوست و پیش از عامل دوم یا بیرون از کسب‌وکار هم پاسخ می‌دهد (ورود، `/me`).
      هر مسیر دیگر صفحهٔ داده بی مستأجر رد می‌شود، پس handler آن همیشه `uow.tenant_id` دارد.
    - `raw_body=<بایت>`: مسیر بدنهٔ خام (فایل) با همین سقف می‌گیرد و handler آن را از `request.stream()` می‌خواند. بدنه پیش
      از تراکنش و پس از سنجش مجوز خوانده می‌شود و در هر تلاش از اول می‌آید. مسیر بی بدنه و بی `raw_body` بدنه نمی‌پذیرد.
    """
    if public and (permission is not None or money_moving or idempotency is Idem.REQUIRED):
        raise ValueError("a public route has no permission, no principal and no idempotency key")
    if personal and (public or permission is not None or tx is TxMode.WRITE):
        raise ValueError("a personal route is for a signed-in person: no permission, not public, no WRITE transaction")
    if money_moving and idempotency is Idem.NONE:
        raise ValueError("a money moving route always takes an idempotency key")
    if replay_fields and not returns_secret:
        raise ValueError("replay_fields is only for a route that returns a secret")
    if secret := sorted(filter(is_secret_name, replay_fields)):
        raise ValueError(f"replay_fields may not name a secret: {secret}")
    if raw_body is not None and (raw_body < 1 or public or tx is not TxMode.WRITE):
        raise ValueError("raw_body is a positive limit in bytes, on a WRITE route that is not public")
    if tx is not TxMode.WRITE and (money_moving or idempotency is Idem.REQUIRED or allow_in_read_only_tenant):
        raise ValueError("only a WRITE route moves money, needs an idempotency key or writes in a read-only tenant")
    if rate_class is RateClass.WRITE and tx is not TxMode.WRITE:
        rate_class = RateClass.REPORT if tx is TxMode.REPORT else RateClass.READ
    policy = RoutePolicy(
        permission=permission,
        tx=tx,
        idempotency=Idem.REQUIRED if money_moving else idempotency,
        money_moving=money_moving,
        rate_class=rate_class,
        isolation=isolation,
        allow_in_read_only_tenant=allow_in_read_only_tenant,
        returns_secret=returns_secret,
        public=public,
        personal=personal,
        retry_safe=retry_safe,
        replay_fields=frozenset(replay_fields),
        raw_body=raw_body,
    )

    def decorate(handler: F) -> F:
        if not inspect.iscoroutinefunction(handler):
            raise TypeError(f"{handler.__qualname__}: an hk_route handler is `async def`")

        async def gate(request: Request) -> Request:
            await _admit(policy, request)
            return request

        @wraps(handler)
        async def endpoint(**arguments: Any) -> Response:
            request: Request = arguments.pop(_GATE)
            return await _serve(policy, handler, request, arguments)

        # gate نخستین وابستگی است: ۴۰۱ و ۴۲۹ پیش از وابستگی‌های دیگر و خطای فیلدها پاسخ داده می‌شوند
        signature = inspect.signature(handler)
        gated = inspect.Parameter(_GATE, inspect.Parameter.KEYWORD_ONLY, annotation=Annotated[Request, Depends(gate)])
        others = [p.replace(kind=inspect.Parameter.KEYWORD_ONLY) for p in signature.parameters.values()]
        endpoint.__signature__ = signature.replace(parameters=[gated, *others])  # type: ignore[attr-defined]
        setattr(endpoint, _POLICY, policy)
        return cast("F", endpoint)

    return decorate


def policy_of(endpoint: Any) -> RoutePolicy | None:
    """سیاست مسیر؛ None یعنی `hk_route` نیست."""
    return cast("RoutePolicy | None", getattr(endpoint, _POLICY, None))


def route_name(operation_id: str) -> str:
    """`core_export_request` ← `core.export.request`: نام مسیر در `core.tenant_write_allowlist` و لاگ."""
    return ".".join(operation_id.split("_", 2))


def resource_type_of(operation_id: str) -> str:
    """`core_api_key_create` ← `core.api_key`: منبع مسیر، همان نامی که `register_renderer` می‌گیرد.

    واژهٔ اول ماژول و واژهٔ آخر عمل است؛ نام منبع خودش می‌تواند چند واژه باشد.
    """
    module, *rest = operation_id.split("_")
    return f"{module}.{'_'.join(rest[:-1] or rest)}"


# ---------------------------------------------------------------- پیش از سنجش بدنه


async def _admit(policy: RoutePolicy, request: Request) -> None:
    context = request_context(request)
    runtime = http_runtime(request.scope)
    anonymous = is_anonymous(context)
    if anonymous and not policy.public:
        raise ProblemError(ErrorCode.AUTH_UNAUTHENTICATED, headers={"WWW-Authenticate": "Bearer"})
    if context.tenant is None and not (policy.public or policy.personal) and runtime.plane is Plane.DATA:
        raise _no_tenant(context)
    await _limit(policy, request, context)
    _check_query(request)
    await _check_body(policy, request)
    if policy.keyed:
        _idempotency_key(policy, request, context)


def _no_tenant(context: RequestContext) -> ProblemError:
    """نشستی که عضو فعال این مستأجر نیست وجود آن را هم نمی‌فهمد؛ عضوی که ورودش نیمه‌کاره است راه کامل کردنش را می‌بیند."""
    return ProblemError(ErrorCode.AUTH_MFA_REQUIRED if context.mfa_pending else ErrorCode.TENANT_NOT_FOUND)


async def _limit(policy: RoutePolicy, request: Request, context: RequestContext) -> None:
    """سقف خود کنشگر. سقف کل مستأجر (`bulk`، `report`) پس از مجوز شمرده می‌شود (`_limit_tenant`)."""
    edge, runtime = edge_of(request.scope), http_runtime(request.scope)
    edge.counted = True
    subject = str(principal_key(context) or ip_subject(edge.ip))
    tenant_id = context.tenant.tenant_id if context.tenant else None
    keys = [RateKey(policy.rate_class, subject, tenant_id)]
    if context.principal.api_key_id is not None:
        keys.insert(0, RateKey(RateClass.PUBLIC_API, str(context.principal.api_key_id), tenant_id))
    for key in keys:
        edge.limited(await enforce(runtime.limiter, key, runtime.policies))


async def _limit_tenant(policy: RoutePolicy, request: Request, context: RequestContext) -> None:
    """همهٔ کاربران یک مستأجر با هم؛ عضوی که مجوز این مسیر را ندارد نباید سهم همکارانش را تمام کند."""
    if policy.rate_class.per_tenant and context.tenant is not None:
        runtime = http_runtime(request.scope)
        key = RateKey(policy.rate_class, "*", context.tenant.tenant_id)
        edge_of(request.scope).limited(await enforce(runtime.limiter, key, runtime.policies))


def _check_query(request: Request) -> None:
    """پارامتر ناشناخته یا تکراری بی‌صدا نادیده گرفته نمی‌شود: فهرستِ فیلترنشده شبیه نتیجهٔ درست است (INV-API-08)."""
    texts = (*request.path_params.values(), *request.query_params.values())
    if any("\x00" in str(value) for value in texts):  # PostgreSQL آن را در متن نمی‌پذیرد
        raise ProblemError(ErrorCode.REQUEST_INVALID)
    if not request.query_params:
        return
    known = _query_names(request.scope["route"])
    for name in request.query_params:
        if name not in known or len(request.query_params.getlist(name)) > 1:
            raise ProblemError(ErrorCode.FILTER_UNSUPPORTED, params={"name": name[:100]})


def _query_names(route: APIRoute) -> frozenset[str]:
    names: frozenset[str] | None = getattr(route, _QUERY_NAMES, None)  # APIRoute هش‌پذیر نیست؛ روی خودش می‌ماند
    if names is None:
        names = frozenset(field.alias for field in get_flat_dependant(route.dependant).query_params)
        setattr(route, _QUERY_NAMES, names)
    return names


def _is_json(request: Request) -> bool:
    return _json_type(request.headers.get("content-type", ""))


def _json_type(content_type: str) -> bool:
    message = Message()
    message["content-type"] = content_type
    subtype = message.get_content_subtype()
    return message.get_content_maintype() == "application" and (subtype == "json" or subtype.endswith("+json"))


async def _check_body(policy: RoutePolicy, request: Request) -> None:
    """بدنهٔ مسیر JSON با نوع محتوای دیگر ۴۱۵ است، نه خطای گمراه‌کنندهٔ فیلد. مسیر بی بدنه، بدنه نمی‌پذیرد: آنچه هیچ‌کس
    نمی‌خواند اشتباه فرستنده است و نباید خوانده یا درهم‌سازی شود."""
    route: APIRoute = request.scope["route"]
    if policy.raw_body is not None:
        return
    if route.body_field is None:
        if request.method in _UNSAFE and await _has_body(request):
            raise ProblemError(ErrorCode.REQUEST_INVALID)
        return
    has_body = "content-type" in request.headers or request.headers.get("content-length", "0") != "0"
    if has_body and not _is_json(request) and not _expects_form(route):
        raise ProblemError(ErrorCode.REQUEST_UNSUPPORTED_MEDIA_TYPE)


async def _has_body(request: Request) -> bool:
    length = request.headers.get("content-length")
    if length is not None:
        return length != "0"
    if "transfer-encoding" not in request.headers:
        return False
    async for chunk in request.stream():
        if chunk:
            return True
    return False


def _expects_form(route: APIRoute) -> bool:
    media_type = getattr(route.body_field.field_info, "media_type", "") if route.body_field else ""
    return media_type != "application/json"


def _idempotency_key(policy: RoutePolicy, request: Request, context: RequestContext) -> str | None:
    """کلید درخواست. کلیدی که جایی برای ثبتش نیست رد می‌شود، نه نادیده: فرستنده آن را ضامن یک بار انجام شدن می‌داند."""
    storable = context.tenant is not None and principal_key(context) is not None
    key = request.headers.get("idempotency-key")
    if key is None:
        if policy.idempotency is Idem.REQUIRED:
            raise ProblemError(ErrorCode.IDEMPOTENCY_KEY_REQUIRED)
        return None
    if not storable or not IDEMPOTENCY_KEY_RE.fullmatch(key):
        raise ProblemError(ErrorCode.IDEMPOTENCY_KEY_INVALID)
    return key


# ---------------------------------------------------------------- تراکنش، idempotency و پاسخ


async def _serve(policy: RoutePolicy, handler: Handler, request: Request, arguments: dict[str, Any]) -> Response:
    context = request_context(request)
    uow_names = [name for name, value in arguments.items() if value is _PENDING]
    in_transaction = bool(uow_names) or policy.tx is TxMode.WRITE
    scope = (
        WriteScope.route(route_name(request.scope["route"].operation_id)) if policy.allow_in_read_only_tenant else None
    )
    tenant_counted = False

    async def authorize(uow: UnitOfWork) -> None:
        nonlocal tenant_counted
        if policy.permission is not None:
            await current_authorizer().scope_filter(uow, policy.permission)
        if not tenant_counted:  # تلاش دوبارهٔ همین درخواست درخواست تازه‌ای نیست
            await _limit_tenant(policy, request, context)
            tenant_counted = True

    async def preflight() -> None:
        async with unit_of_work(context, policy.tx, isolation=policy.isolation, write_scope=scope) as uow:
            await authorize(uow)

    async def respond(uow: UnitOfWork | None, body: SpooledBody | None) -> Response:
        # هر تلاش پاسخ خالی تازه می‌گیرد تا سرآیند تلاش ناموفق نماند، و بدنهٔ خام از اول خوانده می‌شود
        injected = {name: _undecided() for name, value in arguments.items() if type(value) is Response}
        fresh: dict[str, Any] = dict.fromkeys(uow_names, uow)
        if body is not None:
            fresh |= {name: await body.replay(request) for name, value in arguments.items() if value is request}
        try:
            result = await handler(**(arguments | injected | fresh))
            response = _render(request, result, next(iter(injected.values()), None))
        except ValidationError as exc:
            raise _without_values(exc) from None
        _check_answer(policy, request, response)
        if policy.tx is TxMode.REPORT and uow is not None:
            as_of = await uow.session.scalar(_AS_OF)
            if as_of is not None:  # نسخهٔ خواندنی که هنوز هیچ تراکنشی بازپخش نکرده زمان ندارد
                response.headers[DATA_AS_OF_HEADER] = utc_iso(as_of)
        return response

    if not in_transaction:
        if policy.permission is not None or policy.rate_class.per_tenant:
            await _run(preflight, retry_safe=True)
        return await respond(None, None)

    async with _prepared(policy, request, context, preflight) as (keyed, body):

        async def attempt() -> Response:
            async with unit_of_work(context, policy.tx, isolation=policy.isolation, write_scope=scope) as uow:
                await authorize(uow)
                if keyed is None:
                    return await respond(uow, body)
                return await run_idempotent(uow, keyed, lambda: respond(uow, body))

        tenant_id = context.tenant.tenant_id if context.tenant is not None else None
        turn = None if keyed is None else (tenant_id, principal_key(context), keyed.key)
        return await _run(attempt, retry_safe=policy.retry_safe, turn=turn)


@asynccontextmanager
async def _prepared(
    policy: RoutePolicy, request: Request, context: RequestContext, preflight: Callable[[], Awaitable[None]]
) -> AsyncIterator[tuple[IdempotentRequest | None, SpooledBody | None]]:
    """آنچه پیش از تراکنش آماده می‌شود: بدنهٔ خام و درهم‌ساز درخواست. برای بدنهٔ بزرگ هر دو پس از سنجش مجوز است."""
    key = _idempotency_key(policy, request, context) if policy.keyed else None
    if policy.raw_body is not None:
        await _run(preflight, retry_safe=True)
        body = await SpooledBody.read(request)
        try:
            digest = _digest(policy, request, body.digest, is_json=False)
            yield None if key is None else _keyed(policy, request, context, key, digest()), body
        finally:
            await body.aclose()
        return
    if key is None:
        yield None, None
        return
    # مسیر بی بدنه پیش‌تر خالی بودن آن را سنجیده است (`_check_body`)
    content = await request.body() if request.scope["route"].body_field is not None else b""
    digest = _digest(policy, request, content, is_json=_is_json(request))
    if len(content) <= _INLINE_DIGEST:
        request_hash = digest()
    else:
        await _run(preflight, retry_safe=True)
        request_hash = await asyncio.to_thread(digest)
    yield _keyed(policy, request, context, key, request_hash), None


def _digest(policy: RoutePolicy, request: Request, body: bytes, *, is_json: bool) -> Callable[[], bytes]:
    return partial(
        request_digest,
        http_runtime(request.scope).digest_key,
        method=request.method,
        route=request.scope["route"].path,
        path=request.path_params,
        query=request.query_params.multi_items(),
        body=body,
        is_json=is_json,
        max_nodes=MAX_BULK_NODES if policy.rate_class is RateClass.BULK else MAX_JSON_NODES,
    )


def _keyed(
    policy: RoutePolicy, request: Request, context: RequestContext, key: str, request_hash: bytes
) -> IdempotentRequest:
    route: APIRoute = request.scope["route"]
    return IdempotentRequest(
        key=key,
        method=request.method,
        route=route.path,
        request_hash=request_hash,
        ttl=expiry_for(context, bulk=policy.rate_class is RateClass.BULK),
        resource_type=resource_type_of(route.operation_id) if route.operation_id else None,
        replay_fields=policy.replay_fields if policy.returns_secret else None,
    )


class _Turn:
    """نوبت پرسیدن دربارهٔ یک کلید مشغول، میان منتظران همین فرایند. مکث مشترک است و با آزاد شدن کلید صفر می‌شود."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.pause = _BUSY_KEY_PAUSE_S[0]

    async def rest(self) -> None:
        pause, (shortest, longest) = self.pause, _BUSY_KEY_PAUSE_S
        self.pause = min(max(pause, shortest) * 1.5, longest)
        if pause:
            await asyncio.sleep(pause * (1 + secrets.randbelow(100) / 100) / 2)


_turns: WeakValueDictionary[Hashable, _Turn] = WeakValueDictionary()  # نوبتی که هیچ منتظری ندارد خودش از فهرست می‌رود


async def _run[T](attempt: Callable[[], Awaitable[T]], *, retry_safe: bool, turn: Hashable = None) -> T:
    """اجرا با تکرار برخورد سریالی، و صبر برای کلیدی که درخواست هم‌زمان دیگری در دست دارد.

    هر تلاش تراکنش تازه است و میان دو تلاش هیچ اتصالی در دست نیست. منتظران یک کلید (`turn`) در هر فرایند نوبت می‌گیرند
    و هر لحظه فقط یکی از پایگاه داده می‌پرسد: ۵۹ تکرار یک درخواست کند، هرکدام با تلاش خودش، صدها تراکنش در ثانیه
    می‌ساختند و مستأجر دیگر پشت آن‌ها در صف استخر می‌ماند.
    """
    deadline = time.monotonic() + _BUSY_KEY_WAIT_S
    try:
        return await run_with_retry(attempt, retry_safe=retry_safe)
    except BusyIdempotencyKeyError:  # handler هنوز اجرا نشده است، پس `retry_safe` نقشی ندارد
        pass
    mine = _turns.setdefault(turn, _Turn())
    try:
        async with asyncio.timeout(deadline - time.monotonic()):
            await mine.lock.acquire()
    except TimeoutError:
        raise BusyIdempotencyKeyError from None
    try:
        while time.monotonic() + mine.pause <= deadline:
            await mine.rest()
            try:
                answer = await run_with_retry(attempt, retry_safe=retry_safe)
            except BusyIdempotencyKeyError:
                continue
            except Exception:
                mine.pause = 0.0  # کار این یکی نشد، ولی کلید آزاد است
                raise
            mine.pause = 0.0  # درخواست اول تمام شده است: نفر بعد هم بی مکث جواب می‌گیرد
            return answer
        raise BusyIdempotencyKeyError
    finally:
        mine.lock.release()


def _undecided() -> Response:
    """پاسخ تزریقی handler؛ `status_code=None` یعنی handler وضعیتی نگذاشته است (همان قرارداد FastAPI)."""
    response = Response()
    response.status_code = None  # type: ignore[assignment]
    return response


def _without_values(exc: ValidationError) -> RuntimeError:
    """مدل پاسخ با مقدار handler نمی‌خواند: باگ ماست. متن pydantic مقدار فیلد را دارد و آن می‌تواند راز باشد."""
    wrong = ", ".join(f"{'.'.join(map(str, e['loc']))} ({e['type']})" for e in exc.errors(include_input=False)[:20])
    return RuntimeError(f"the handler built an invalid {exc.title}: {wrong}")


def _check_answer(policy: RoutePolicy, request: Request, response: Response) -> None:
    """قرارداد پاسخ، با کلید یا بی کلید یکسان؛ وگرنه خطا فقط روزی دیده می‌شود که کلاینتی کلید بفرستد."""
    path = request.scope["route"].path
    if response.status_code >= HTTPStatus.BAD_REQUEST:
        raise RuntimeError(f"{path}: an hk_route handler reports an error with ProblemError, not with a response")
    if not policy.keyed:
        return
    body = getattr(response, "body", None)
    if body is None or (body and not _json_type(response.headers.get("content-type", ""))):
        raise RuntimeError(f"{path}: a route with an idempotency key answers with JSON or nothing; else use Idem.NONE")


@lru_cache(maxsize=4096)
def _adapter(model: Hashable) -> TypeAdapter[Any]:
    return TypeAdapter(model)


def _render(request: Request, result: Any, injected: Response | None) -> Response:
    """نتیجهٔ handler ← پاسخ JSON با نوع و وضعیت اعلام‌شدهٔ مسیر. منبع نسخه‌دار خودش `ETag` می‌گیرد."""
    route = request.scope["route"]
    if isinstance(result, Response):
        response = result
    else:
        status = (injected.status_code if injected is not None else None) or route.status_code
        if result is None and route.response_model is None:
            response = Response(status_code=status or HTTPStatus.NO_CONTENT)
        else:
            model: Any = route.response_model if route.response_model is not None else type(result)
            adapter = _adapter(model)
            content = adapter.dump_json(adapter.validate_python(result), by_alias=True)
            response = Response(content, status_code=status or HTTPStatus.OK, media_type="application/json")
    if injected is not None:
        own = {b"content-length", b"content-type"}
        response.raw_headers.extend(pair for pair in injected.raw_headers if pair[0] not in own)
    version = getattr(result, "row_version", None) if isinstance(result, BaseModel) else None
    if isinstance(version, int) and "etag" not in response.headers:
        response.headers["etag"] = etag(version)
    return response
