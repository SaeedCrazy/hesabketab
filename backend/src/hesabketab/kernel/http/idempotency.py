"""idempotency درون تراکنش کار (۰۱ §۴-۱ و §۵-۸؛ R-IDEM، INV-IDEM-01..03، INV-API-02/03، INV-SEC-07).

ردیف کلید نخستین نوشتن تراکنش و پاسخ آن آخرین نوشتن پیش از ممیزی است؛ پس کلید و اثر با هم commit می‌شوند یا هیچ‌کدام.
درخواست هم‌زمانِ همان کلید درون پایگاه داده صبر نمی‌کند، چون هر انتظار یک اتصال مشترک را نگه می‌داشت: قفل مشورتی بی انتظار
`BusyIdempotencyKeyError` می‌دهد و `hk_route` بیرون از تراکنش صبر و دوباره تلاش می‌کند. اگر درخواست اول commit شود پاسخش
بازپخش می‌شود و اگر برگردد همین درخواست از نو اجرا می‌شود. ایندکس یکتا ضامن آخر است. پاسخ خطا هرگز ذخیره نمی‌شود، چون خطا
تراکنش را برمی‌گرداند.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any, NoReturn, Protocol, cast
from uuid import UUID

import structlog
from sqlalchemy import RowMapping, text
from sqlalchemy.exc import DBAPIError
from starlette.responses import Response

from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.context import RequestContext
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.db_errors import database_error
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.ids import uuid7

__all__ = [
    "IDEMPOTENCY_KEY_RE",
    "MAX_BULK_NODES",
    "MAX_JSON_NODES",
    "MAX_STORED_BODY",
    "REPLAYED_HEADER",
    "BusyIdempotencyKeyError",
    "IdempotentRequest",
    "ResourceRenderer",
    "expiry_for",
    "is_secret_name",
    "principal_key",
    "register_renderer",
    "rendered_resources",
    "request_digest",
    "run_idempotent",
]

IDEMPOTENCY_KEY_RE = re.compile(r"[A-Za-z0-9._:-]{16,255}")
REPLAYED_HEADER = "Idempotent-Replayed"
MAX_STORED_BODY = 256 * 1024
MAX_JSON_DEPTH = 64
MAX_JSON_NODES = 50_000
MAX_BULK_NODES = 250_000
MAX_POINTER = 512
_IN_PROGRESS_RETRY_S = "2"
_INTERACTIVE_TTL = timedelta(hours=24)
_UNATTENDED_TTL = timedelta(days=7)
_REPLAY_HEADERS = ("etag", "location")  # تنها سرآیندهایی که همراه پاسخ ذخیره می‌شوند؛ کوکی هرگز
_SECRET_KEY_RE = re.compile(
    r"(?:secret|token|password|pin|otp|enrollment_code|api_key|private_key|[a-z0-9_]+_(?:secret|token|password))"
)  # همان فهرست core.jsonb_secret_paths
_ALWAYS_REPLAYED = frozenset({"id", "row_version"})
log = structlog.get_logger("hesabketab.http")


class ResourceRenderer(Protocol):
    async def __call__(self, uow: UnitOfWork, resource_id: UUID) -> Response: ...


@dataclass(frozen=True, slots=True)
class IdempotentRequest:
    key: str
    method: str
    route: str  # الگوی مسیر، مثل /api/v1/sales/invoices/{id}/post
    request_hash: bytes
    ttl: timedelta = _INTERACTIVE_TTL
    resource_type: str | None = None
    # None: همهٔ پاسخ ذخیره می‌شود. وگرنه پاسخ راز دارد و فقط `id`، `row_version` و همین فیلدهای سطح اول می‌مانند
    replay_fields: frozenset[str] | None = None


class BusyIdempotencyKeyError(ProblemError):
    """درخواست اول هنوز در جریان است (`409 core.idempotency.in_progress`)؛ handler این یکی اجرا نشده است."""

    def __init__(self) -> None:
        super().__init__(ErrorCode.IDEMPOTENCY_IN_PROGRESS, headers={"Retry-After": _IN_PROGRESS_RETRY_S})


_renderers: dict[str, ResourceRenderer] = {}


def register_renderer(resource_type: str, render: ResourceRenderer) -> None:
    """نمای جاری `<module>.<resource>`ی که پاسخ ساختش از سقف ذخیره بزرگ‌تر است (۰۱ §۸ سناریوی ۱۷)."""
    if _renderers.setdefault(resource_type, render) is not render:
        raise RuntimeError(f"replay renderer of {resource_type} is already registered")


def is_secret_name(name: str) -> bool:
    """آیا پایگاه داده فیلدی با این نام را در پاسخ ذخیره‌شده رد می‌کند (`HK_IDEMPOTENCY_SECRET`)؟"""
    return _SECRET_KEY_RE.fullmatch(name) is not None


def rendered_resources() -> frozenset[str]:
    """منبع‌هایی که نمای بازپخش دارند؛ `hk lint routes` می‌سنجد که هرکدام مسیری دارد."""
    return frozenset(_renderers)


def principal_key(ctx: RequestContext) -> UUID | None:
    """صاحب کلید: کلید API، دستگاه، کاربر یا جلسهٔ پشتیبانی بی کاربر هدف. None یعنی درخواست بی‌هویت است."""
    return ctx.principal.id or (ctx.impersonation.session_id if ctx.impersonation else None)


def expiry_for(ctx: RequestContext, *, bulk: bool) -> timedelta:
    """کمترین مدت نگه‌داری: مرورگر ۲۴ ساعت؛ کلاینتی که بی حضور کاربر و پس از قطعی طولانی تکرار می‌کند ۷ روز.

    مدیر مستأجر با تنظیم `core.idempotency.retention_s` فقط آن را بلندتر می‌کند (`_CLAIM`): مدت کوتاه‌تر از این یعنی تکرار
    صندوقی که دو روز قطع بوده دوباره اجرا می‌شود (ADR 0013 §۵).
    """
    unattended = bulk or ctx.principal.api_key_id is not None or ctx.principal.device_id is not None
    return _UNATTENDED_TTL if unattended else _INTERACTIVE_TTL


# ---------------------------------------------------------------- درهم‌سازی درخواست


def _reject_constant(name: str) -> NoReturn:
    raise ValueError(f"{name} is not JSON")


def _children(value: object) -> Iterator[tuple[object, object]] | None:
    if isinstance(value, dict):
        return iter(value.items())
    return iter(enumerate(value)) if isinstance(value, list) else None


def _check_json(root: object, max_nodes: int) -> None:
    """عدد اعشاری در JSON پذیرفته نیست: هر فرستنده آن را جور دیگری گرد می‌کند و hash بازتولیدپذیر نمی‌ماند.

    پیمایش فقط به اندازهٔ عمق حافظه می‌گیرد و نشانی فیلد فقط برای خطا ساخته می‌شود؛ بدنهٔ کوچک با کلید بلند و آرایهٔ بزرگ
    نباید حافظهٔ فرایند را پر کند.
    """
    path: list[object] = []
    levels: list[Iterator[tuple[object, object]]] = [iter(((None, root),))]
    nodes = 0
    while levels:
        step = next(levels[-1], None)
        if step is None:
            levels.pop()
            if path:
                path.pop()
            continue
        key, value = step
        nodes += 1
        if nodes > max_nodes:
            raise ProblemError(ErrorCode.REQUEST_INVALID)
        if isinstance(value, Decimal):
            raise _refused(path, key, ErrorCode.VALIDATION_DECIMAL_STRING)
        if isinstance(value, int) and abs(value) >= 2**53:
            raise _refused(path, key, ErrorCode.VALIDATION_RANGE)
        children = _children(value)
        if children is not None:
            if len(levels) > MAX_JSON_DEPTH:
                raise ProblemError(ErrorCode.REQUEST_INVALID)
            path.append(key)
            levels.append(children)


def _refused(path: Sequence[object], key: object, code: ErrorCode) -> ProblemError:
    """خطای فیلد با JSON Pointer. نشانی بلندتر از سقف به نزدیک‌ترین والدی که جا می‌شود کوتاه می‌شود."""
    pointer = ""
    for part in [*path, key][1:]:  # نخستین کلید، ریشه است
        longer = f"{pointer}/{str(part)[:MAX_POINTER].replace('~', '~0').replace('/', '~1')}"
        if len(longer) > MAX_POINTER:
            break
        pointer = longer
    return ProblemError(ErrorCode.VALIDATION_FAILED, errors=[FieldError(pointer=pointer, code=code.value)])


def _strict_json(body: bytes, max_nodes: int) -> Any:
    """بدنهٔ JSON برای hash. آنچه JSON نیست، یا بازتولیدپذیر نیست، پیش از hash با ۴xx رد می‌شود."""
    try:
        parsed = json.loads(body, parse_float=Decimal, parse_constant=_reject_constant)
    except (ValueError, RecursionError):  # JSONDecodeError و UnicodeDecodeError هر دو ValueError هستند
        raise ProblemError(ErrorCode.REQUEST_INVALID) from None
    _check_json(parsed, max_nodes)
    return parsed


def request_digest(
    secret: bytes,
    *,
    method: str,
    route: str,
    path: Mapping[str, Any],
    query: list[tuple[str, str]],
    body: bytes,
    is_json: bool,
    max_nodes: int = MAX_JSON_NODES,
) -> bytes:
    """HMAC-SHA256 درخواست خام، پیش از پیش‌فرض‌های Pydantic. بدنهٔ دودویی با hash خودش وارد می‌شود.

    کلید بیرون از پایگاه داده است: بدنهٔ کم‌آنتروپی (PIN، کد، مبلغ) از روی SHA-256 بی کلید در چند ثانیه حدس زده می‌شد.
    """
    content: Any = None
    if body:
        content = _strict_json(body, max_nodes) if is_json else {"sha256": hashlib.sha256(body).hexdigest()}
    parts = [
        method.encode(),
        route.encode(),
        jcs({k: str(v) for k, v in path.items()}),
        jcs(sorted([k, v] for k, v in query)),
    ]
    try:
        parts.append(jcs(content))
    except ValueError:  # جانشین تنها در متن: UTF-8 ندارد
        raise ProblemError(ErrorCode.REQUEST_INVALID) from None
    return hmac.digest(secret, b"\n".join(parts), "sha256")


# ---------------------------------------------------------------- ردیف کلید

_TRY_LOCK = text(
    "SELECT pg_try_advisory_xact_lock(hashtextextended("
    "concat_ws(':', 'hk.idem', core.current_tenant_id(), CAST(:principal AS uuid), CAST(:key AS text)), 0))"
)
_RETENTION_SETTING = "core.idempotency.retention_s"
_CLAIM = text(
    "INSERT INTO core.idempotency_key"
    " (tenant_id, id, principal_id, idem_key, method, route, request_hash, resource_type, expires_at)"
    " VALUES (core.current_tenant_id(), :id, :principal, :key, :method, :route, :hash, :resource_type,"
    "         now() + make_interval(secs => greatest(CAST(:ttl AS float8),"
    "                                 (core.setting_effective(:retention_setting) #>> '{}')::float8)))"
    " ON CONFLICT (tenant_id, principal_id, idem_key) DO NOTHING RETURNING id"
)
_STORED = text(
    "SELECT method, route, request_hash, response_status, response_body::text AS response_body, response_headers,"
    " resource_type, resource_id FROM core.idempotency_key WHERE principal_id = :principal AND idem_key = :key"
)
_COMPLETE = text(
    "UPDATE core.idempotency_key SET response_status = :status, response_body = CAST(:body AS jsonb),"
    " response_headers = CAST(:headers AS jsonb), resource_id = :resource_id WHERE id = :id"
)
# قفل ردیف، یا snapshotی که ردیف تازهٔ درخواست اول را نمی‌بیند: در هر دو درخواست اول همین حالا کار کرده است
_HELD_BY_ANOTHER = frozenset({"55P03", "40001"})
_DATA_EXCEPTION = "22"


async def run_idempotent(
    uow: UnitOfWork, req: IdempotentRequest, handler: Callable[[], Awaitable[Response]]
) -> Response:
    """`handler` را حداکثر یک بار برای هر (مستأجر، صاحب کلید، کلید) اجرا می‌کند و تکرار را از ردیف ذخیره‌شده پاسخ می‌دهد.

    باید پیش از هر نوشتن دیگر تراکنش صدا زده شود. اگر درخواست دیگری همین کلید را در دست دارد بی انتظار
    `BusyIdempotencyKeyError` می‌دهد؛ صبر و تلاش دوباره با تراکنش تازه کار `hk_route` است.
    """
    principal = principal_key(uow.ctx)
    if principal is None:
        raise RuntimeError("an idempotent request needs a principal")
    owner = {"principal": principal, "key": req.key}
    if not uow.writable:
        # مستأجر پس از انجام کار غیرفعال شده است: تکرار باز پاسخ می‌گیرد، ولی کار تازه ۴۲۳ می‌شود
        stored = (await uow.session.execute(_STORED, owner)).mappings().one_or_none()
        if stored is not None:
            return await _replay(uow, req, stored)
    claim = owner | {
        "id": uuid7(),
        "method": req.method,
        "route": req.route,
        "hash": req.request_hash,
        "resource_type": req.resource_type,
        "ttl": req.ttl.total_seconds(),
        "retention_setting": _RETENTION_SETTING,
    }
    if not await uow.session.scalar(_TRY_LOCK, owner):
        raise BusyIdempotencyKeyError
    try:
        row_id = await uow.session.scalar(_CLAIM, claim)
    except DBAPIError as exc:
        error = database_error(exc)
        if error is not None and error.sqlstate in _HELD_BY_ANOTHER:
            raise BusyIdempotencyKeyError from None
        raise
    if row_id is None:
        stored = (await uow.session.execute(_STORED, owner)).mappings().one_or_none()
        if stored is None:  # پاک‌سازی ردیف منقضی میان دو دستور؛ درخواست بعدی از نو اجرا می‌شود
            raise BusyIdempotencyKeyError
        return await _replay(uow, req, stored)

    response = await handler()
    completed = _completion(req, response)

    async def complete() -> None:
        try:
            await uow.session.execute(_COMPLETE, {"id": row_id} | completed)
        except DBAPIError as exc:
            error = database_error(exc)
            if error is not None and (error.sqlstate or "").startswith(_DATA_EXCEPTION):
                # مثلاً U+0000: خطای پاسخ ماست، نه ورودی کاربر؛ نگاشت عمومی آن را ۴۲۲ می‌کرد
                raise RuntimeError(f"{req.method} {req.route}: the answer cannot be stored for a replay") from None
            raise

    uow.on_complete(complete)
    return response


def _completion(req: IdempotentRequest, response: Response) -> dict[str, Any]:
    raw = bytes(response.body)
    body: str | None = None
    resource_id: UUID | None = None
    if raw:
        content = json.loads(raw)
        resource_id = _resource_id(content)
        if req.replay_fields is not None:
            content = _without_secrets(content, req.replay_fields)
        body = json.dumps(content, ensure_ascii=False)
        if len(raw) > MAX_STORED_BODY:
            if resource_id is not None and req.resource_type in _renderers:
                body = None
            else:  # بی نمای جاری، پاسخ کامل نگه داشته می‌شود: بازپخش از صرفه‌جویی مهم‌تر است
                log.warning("idempotency_body_large", route=req.route, bytes=len(raw))
    headers = {name: response.headers[name] for name in _REPLAY_HEADERS if name in response.headers}
    return {"status": response.status_code, "body": body, "headers": json.dumps(headers), "resource_id": resource_id}


def _resource_id(content: object) -> UUID | None:
    value = content.get("id") if isinstance(content, dict) else None
    try:
        return UUID(value) if isinstance(value, str) else None
    except ValueError:
        return None


def _without_secrets(content: object, allowed: frozenset[str]) -> dict[str, Any]:
    """فهرست سفید: رازی که نامش پیش‌بینی نشده (`otpauth_uri`، `recovery_codes`، `code`) هم ذخیره نمی‌شود."""

    def clean(value: object) -> object:
        if isinstance(value, dict):
            return {k: clean(v) for k, v in value.items() if not is_secret_name(k)}
        return [clean(v) for v in value] if isinstance(value, list) else value

    if not isinstance(content, dict):
        raise RuntimeError("a returns_secret route must return a JSON object")
    kept = {name: value for name, value in content.items() if name in _ALWAYS_REPLAYED or name in allowed}
    return cast("dict[str, Any]", clean(kept)) | {"secret_shown_once": True}


async def _replay(uow: UnitOfWork, req: IdempotentRequest, stored: RowMapping) -> Response:
    if (stored["method"], stored["route"], bytes(stored["request_hash"])) != (req.method, req.route, req.request_hash):
        raise ProblemError(ErrorCode.IDEMPOTENCY_KEY_REUSED)
    status, body = stored["response_status"], stored["response_body"]
    if body is None and stored["resource_id"] is not None and stored["resource_type"] in _renderers:
        response = await _renderers[stored["resource_type"]](uow, stored["resource_id"])
        response.status_code = status
        response.headers[REPLAYED_HEADER] = "true; rendered=current"
        return response
    headers = {**stored["response_headers"], REPLAYED_HEADER: "true"}
    return Response(body, status_code=status, headers=headers, media_type="application/json" if body else None)
