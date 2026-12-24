"""مقصدهای webhook و تحویل‌هایشان (۰۱ §۵-۱۰، ۰۲ §۶؛ INV-OBX-03، INV-API-10؛ ADR 0015 §۸).

- راز ۳۲ بایت تصادفی است، یک بار نشان داده می‌شود و مهرشده می‌ماند. پس از چرخش، راز پیشین ۲۴ ساعت همراه تازه امضا می‌کند.
- نشانی هنگام ثبت سنجیده می‌شود و پیش از هر ارسال دوباره، با همان IP که اتصال به آن باز می‌شود.
- رویداد همهٔ شرکت‌ها به هر مقصد می‌رود، پس فقط نقشی که به شرکت یا شعبه‌ای محدود نیست مقصدها را می‌بیند و می‌سازد.
- نشانی کامل را فقط مدیر مقصدها می‌بیند، نه پشتیبان و نه پاسخ نوشتن که برای تکرار نگه داشته می‌شود.
- حذف یعنی خاموشی همیشگی: ردیف برای تاریخچهٔ تحویل‌ها می‌ماند، ولی رازش پاک و خودش ناپیدا می‌شود.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import SimpleNamespace
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, Field, StrictBool, StringConstraints
from sqlalchemy import Select, func

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.core import WebhookEndpointTested
from hesabketab.core.api.authz import AuthzService, critical_actor
from hesabketab.core.domain.webhooks import (
    API_VERSION,
    HIDDEN_PATH,
    ROTATION_OVERLAP,
    new_secret,
    shown_address,
    shown_secret,
)
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.core.infra.webhooks import REMOVED, EndpointRow, WebhookRepository
from hesabketab.core.jobs.webhooks import send_soon
from hesabketab.kernel.db.outbox import insert_events, pending_event
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.http.meta import event_models
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.outbound.policy import EgressDeniedError
from hesabketab.kernel.security.keys import KeyPurpose, SealAad, SealedBlob
from hesabketab.kernel.text.normalize import fa_normalize_text

__all__ = [
    "MAX_ENDPOINTS",
    "WebhookDeliveryOut",
    "WebhookEndpointCreated",
    "WebhookEndpointIn",
    "WebhookEndpointOut",
    "WebhookEndpointPatch",
    "WebhookService",
]

READ, MANAGE = "core.webhook.read", "core.webhook.manage"
MAX_ENDPOINTS = 20
_HURRIED = 500  # تحویل‌هایی که با روشن شدن مقصد همان لحظه می‌روند؛ بقیه در بررسی روزانهٔ خودشان
_TABLE = "core.webhook_endpoint"

type EndpointStatus = Literal["active", "paused", "disabled"]
type DeliveryStatus = Literal["pending", "running", "succeeded", "dead"]
Url = Annotated[str, StringConstraints(min_length=9, max_length=2048, pattern=r"^https?://\S+$")]


def _visible(value: str) -> str:
    text = fa_normalize_text(value)
    if not text:  # نویسهٔ پنهان هم متن نیست
        raise ValueError("the text is empty")
    return text


Description = Annotated[str, StringConstraints(max_length=200), AfterValidator(_visible)]
EventTypes = Annotated[
    list[Annotated[str, StringConstraints(max_length=150)]],
    Field(min_length=1, max_length=100, description="Names from `/meta/event-types`."),
]
_PRIVATE = "Only on your own server installation: the address may be in your local network, also with plain http."


class WebhookEndpointIn(Dto):
    url: Url
    event_types: EventTypes
    description: Description | None = None
    allow_private_network: StrictBool = Field(default=False, description=_PRIVATE)


class WebhookEndpointPatch(Dto):
    """فقط کلیدهای فرستاده‌شده عوض می‌شوند؛ `null` توضیح را برمی‌دارد."""

    url: Url | None = None
    event_types: EventTypes | None = None
    description: Description | None = None
    allow_private_network: StrictBool | None = Field(default=None, description=_PRIVATE)
    status: Literal["active", "paused"] | None = Field(
        default=None, description="`active` also turns on an endpoint that was switched off after a week of failures."
    )


class WebhookEndpointOut(Dto):
    id: UUID
    url: str = Field(
        description="Some services put a key in the path, so it is `***` here. Whoever manages webhooks reads the "
        "whole address with GET."
    )
    description: str | None
    event_types: list[str]
    api_version: str = Field(description="Version of the message body. It never changes for an endpoint.")
    status: EndpointStatus
    disabled_reason: str | None = Field(description="`failing_7d`: no successful answer for seven days.")
    secret_prev_expires_at: AwareDatetime | None = Field(
        description="Until then messages are signed with the previous secret too."
    )
    failure_streak: int = Field(description="Failed attempts since the last success.")
    first_failure_at: AwareDatetime | None = Field(
        description="Start of the current run of failures. Empty after a success, and when no message is waiting."
    )
    allow_private_network: bool
    created_by: UUID
    created_at: AwareDatetime
    updated_at: AwareDatetime
    row_version: int

    @classmethod
    def from_row(cls, row: Any, *, whole_address: bool = False) -> Self:
        shown = {name: getattr(row, name) for name in WebhookEndpointOut.model_fields}
        return cls(**(shown if whole_address else shown | {"url": shown_address(row.url)}))


class WebhookEndpointCreated(WebhookEndpointOut):
    secret: str | None = Field(
        default=None,
        description="Shown once, for checking `webhook-signature`. "
        "A repeated request with the same Idempotency-Key does not have it.",
    )


class WebhookDeliveryOut(Dto):
    id: UUID
    endpoint_id: UUID
    event_id: UUID = Field(description="The `webhook-id` header; the same in every attempt.")
    event_type: str
    status: DeliveryStatus
    attempts: int
    next_attempt_at: AwareDatetime
    last_response_status: int | None
    last_response_ms: int | None
    last_error: str | None = Field(description="Code of the last failure; the answer itself is not kept.")
    created_at: AwareDatetime
    succeeded_at: AwareDatetime | None

    @classmethod
    def from_row(cls, row: Any) -> Self:
        return cls(**{name: getattr(row, name) for name in cls.model_fields})


class WebhookService:
    def __init__(self) -> None:
        self._rows = WebhookRepository()

    # ------------------------------------------------------------ خواندن

    async def endpoints(self, uow: UnitOfWork) -> Select[Any]:
        await _whole_business(uow, READ)
        return self._rows.endpoints(uow)

    async def deliveries(self, uow: UnitOfWork) -> Select[Any]:
        await _whole_business(uow, READ)
        return self._rows.deliveries(uow)

    async def get(self, uow: UnitOfWork, endpoint_id: UUID) -> WebhookEndpointOut:
        await _whole_business(uow, READ)
        whole = await _sees_address(uow)
        return WebhookEndpointOut.from_row(await self._existing(uow, endpoint_id), whole_address=whole)

    async def shown(self, uow: UnitOfWork) -> Callable[[Mapping[str, Any]], WebhookEndpointOut]:
        """سازندهٔ ردیف فهرست برای همین کاربر."""
        whole = await _sees_address(uow)
        return lambda row: WebhookEndpointOut.from_row(SimpleNamespace(**row), whole_address=whole)

    # ------------------------------------------------------------ مدیریت

    async def create_endpoint(self, uow: UnitOfWork, body: WebhookEndpointIn) -> WebhookEndpointCreated:
        by = await _manager(uow)
        _check_target(uow, body.url, allow_private_network=body.allow_private_network)
        event_types = _known(body.event_types)
        await self._rows.lock_limit(uow)
        if await self._rows.count(uow) >= MAX_ENDPOINTS:
            raise ProblemError(ErrorCode.WEBHOOK_LIMIT_REACHED, params={"max": MAX_ENDPOINTS})
        endpoint_id, secret = uuid7(), new_secret()
        row = await self._rows.add(
            uow,
            {
                "id": endpoint_id,
                "url": body.url,
                "description": body.description,
                "event_types": event_types,
                "api_version": API_VERSION,
                "secret_sealed": await _seal(uow, endpoint_id, "secret_sealed", secret),
                "allow_private_network": body.allow_private_network,
                "created_by": by,
            },
        )
        _record(uow, row, "created", {"event_types": event_types, "allow_private_network": row.allow_private_network})
        return _with_secret(row, secret)

    async def update(
        self, uow: UnitOfWork, endpoint_id: UUID, body: WebhookEndpointPatch, expected_version: int
    ) -> WebhookEndpointOut:
        await _manager(uow)
        now = await self._versioned(uow, endpoint_id, expected_version)
        sent = body.model_dump(exclude_unset=True)
        if missing := [name for name, value in sent.items() if value is None and name != "description"]:
            required = [FieldError(pointer=f"/{name}", code=ErrorCode.VALIDATION_FAILED) for name in missing]
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=required)
        url = sent.get("url", now.url)
        private = sent.get("allow_private_network", now.allow_private_network)
        if {"url", "allow_private_network"} & sent.keys():
            _check_target(uow, url, allow_private_network=private)
        if "event_types" in sent:
            sent["event_types"] = _known(sent["event_types"])
        restarted = sent.get("status") == "active" and now.status != "active"
        if restarted or url != now.url:  # شمارش شکست از نو؛ مقصد تازه بدهکار مقصد پیشین نیست
            sent |= {"failure_streak": 0, "first_failure_at": None}
        if "status" in sent:
            sent["disabled_reason"] = None
        changed = {name: value for name, value in sent.items() if value != getattr(now, name)}
        if not changed:
            return WebhookEndpointOut.from_row(now)
        row = await self._rows.update_endpoint(uow, endpoint_id, changed)
        if restarted:
            for delivery_id in await self._rows.hurry(uow, endpoint_id, _HURRIED):
                await send_soon(uow, delivery_id)
        _record(uow, row, "updated", {"fields": sorted(changed), "status": row.status})
        return WebhookEndpointOut.from_row(row)

    async def remove(self, uow: UnitOfWork, endpoint_id: UUID, expected_version: int) -> None:
        await _manager(uow)
        now = await self._versioned(uow, endpoint_id, expected_version)
        gone = {"secret_sealed": b"", "secret_prev_sealed": None, "secret_prev_expires_at": None}
        values = {"status": "disabled", "disabled_reason": REMOVED, **gone}
        await self._rows.update_endpoint(uow, endpoint_id, values)
        dropped = await self._rows.give_up(uow, endpoint_id, "endpoint_removed")
        _record(uow, now, "removed", {"dropped_deliveries": dropped})

    async def rotate_secret(self, uow: UnitOfWork, endpoint_id: UUID) -> WebhookEndpointCreated:
        """راز تازه. راز پیشین تا ۲۴ ساعت دیگر هم امضا می‌کند تا گیرنده فرصت عوض کردن داشته باشد؛ راز پیش از آن نه."""
        await _manager(uow)
        now = await self._existing(uow, endpoint_id, lock=True)
        previous = await _unseal(uow, endpoint_id, "secret_sealed", now.secret_sealed)
        secret = new_secret()
        row = await self._rows.update_endpoint(
            uow,
            endpoint_id,
            {
                "secret_sealed": await _seal(uow, endpoint_id, "secret_sealed", secret),
                "secret_prev_sealed": await _seal(uow, endpoint_id, "secret_prev_sealed", previous),
                "secret_prev_expires_at": func.now() + ROTATION_OVERLAP,
            },
        )
        _record(uow, row, "secret_rotated", {})
        return _with_secret(row, secret)

    # ------------------------------------------------------------ ارسال

    async def test(self, uow: UnitOfWork, endpoint_id: UUID) -> WebhookDeliveryOut:
        """یک رویداد واقعی فقط برای همین مقصد؛ نتیجه‌اش مثل هر تحویل دیگر در فهرست تحویل‌ها دیده می‌شود."""
        await _manager(uow)
        row = await self._existing(uow, endpoint_id, lock=True)
        _require_active(row)
        event = WebhookEndpointTested(endpoint_id=endpoint_id)
        # تحویل به ردیف رویداد FK دارد، پس رویداد همین حالا نوشته می‌شود، نه در پایان تراکنش
        pending = pending_event(event, aggregate_type=_TABLE, aggregate_id=endpoint_id, company_id=None)
        await insert_events(uow.session, uow.ctx, [pending], causation_id=None)
        event_id = await self._rows.last_event(uow, event.EVENT_TYPE, endpoint_id)
        [delivery_id] = await self._rows.add_deliveries(uow, event_id, [endpoint_id])
        await send_soon(uow, delivery_id)
        _record(uow, row, "tested", {"delivery_id": delivery_id})
        return await self._delivery(uow, delivery_id)

    async def replay(self, uow: UnitOfWork, delivery_id: UUID) -> WebhookDeliveryOut:
        """تحویل دوباره با همان `webhook-id`؛ گیرندهٔ درست پیام تکراری را از روی آن می‌شناسد. تحویل پایان‌یافته یک دور
        تازهٔ هفت‌روزه می‌گیرد و تحویل منتظر همین حالا می‌رود."""
        await _manager(uow)
        shown = await self._delivery(uow, delivery_id)
        endpoint = await self._rows.endpoint(uow, shown.endpoint_id, lock=True)
        if endpoint is None or endpoint.disabled_reason == REMOVED:
            raise ProblemError(ErrorCode.WEBHOOK_NOT_ACTIVE)
        _require_active(endpoint)
        delivery = await self._rows.lock_delivery(uow, delivery_id)
        if delivery is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        if delivery.status == "running" and delivery.is_leased:
            raise ProblemError(ErrorCode.WEBHOOK_DELIVERY_RUNNING)
        values: dict[str, Any] = {"next_attempt_at": func.now()}
        if delivery.status != "pending":
            values |= {"status": "pending", "attempts": 0, "succeeded_at": None}
            values |= {"lease_owner": None, "lease_expires_at": None}
        await self._rows.update_delivery(uow, delivery_id, values)
        await send_soon(uow, delivery_id)
        _record(uow, endpoint, "redelivered", {"delivery_id": delivery_id, "event_id": delivery.event_id})
        return await self._delivery(uow, delivery_id)

    # ------------------------------------------------------------ کمکی

    async def _existing(self, uow: UnitOfWork, endpoint_id: UUID, *, lock: bool = False) -> EndpointRow:
        row = await self._rows.endpoint(uow, endpoint_id, lock=lock)
        if row is None or row.disabled_reason == REMOVED:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    async def _versioned(self, uow: UnitOfWork, endpoint_id: UUID, expected_version: int) -> EndpointRow:
        row = await self._existing(uow, endpoint_id, lock=True)
        if row.row_version != expected_version:
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        return row

    async def _delivery(self, uow: UnitOfWork, delivery_id: UUID) -> WebhookDeliveryOut:
        row = await self._rows.delivery(uow, delivery_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return WebhookDeliveryOut.from_row(row)


async def _whole_business(uow: UnitOfWork, permission: str) -> None:
    """کاتالوگ این دو مجوز بُعد شرکت ندارد، پس محدودیت نقش را همین‌جا می‌خوانیم؛ وگرنه مدیر شرکت «الف» رویدادهای شرکت
    «ب» را برای خودش می‌فرستاد."""
    grants = (await AuthzService().effective(uow)).grants
    if any(grant.gives(permission) and not grant.scopes for grant in grants):
        return
    if permission == MANAGE:
        uow.record_audit(AuditEntry(action=permission, outcome="denied"))
    raise ProblemError(ErrorCode.AUTH_FORBIDDEN)


async def _manager(uow: UnitOfWork) -> UUID:
    by = await critical_actor(uow, MANAGE)
    await _whole_business(uow, MANAGE)
    return by


async def _sees_address(uow: UnitOfWork) -> bool:
    return uow.ctx.impersonation is None and await current_authorizer().holds(uow, MANAGE)


def _require_active(row: EndpointRow) -> None:
    if row.status != "active":
        raise ProblemError(ErrorCode.WEBHOOK_NOT_ACTIVE)


def _invalid(pointer: str, code: ErrorCode) -> ProblemError:
    return ProblemError(ErrorCode.VALIDATION_FAILED, errors=[FieldError(pointer=pointer, code=code)])


def _check_target(uow: UnitOfWork, url: str, *, allow_private_network: bool) -> None:
    runtime = service_runtime()
    if url.endswith(HIDDEN_PATH):  # نشانی پوشیدهٔ پاسخ ما، نه نشانی واقعی
        raise _invalid("/url", ErrorCode.WEBHOOK_URL_NOT_ALLOWED)
    if allow_private_network and runtime.settings.deployment == "saas":
        raise _invalid("/allow_private_network", ErrorCode.WEBHOOK_PRIVATE_NETWORK_UNAVAILABLE)
    try:
        runtime.webhook_client(uow.tenant_id, allow_private_network=allow_private_network).check(url)
    except EgressDeniedError as exc:
        raise _invalid("/url", ErrorCode.WEBHOOK_URL_NOT_ALLOWED) from exc
    if url.startswith("http:") and not allow_private_network:  # CHECK همان جدول؛ در توسعه هم loopback پرچم می‌خواهد
        raise _invalid("/url", ErrorCode.WEBHOOK_URL_NOT_ALLOWED)


def _known(event_types: list[str]) -> list[str]:
    models = {name for name, model in event_models().items() if model.SUBSCRIBABLE}
    unknown = [
        FieldError(pointer=f"/event_types/{index}", code=ErrorCode.WEBHOOK_EVENT_TYPE_UNKNOWN)
        for index, name in enumerate(event_types)
        if name not in models
    ]
    if unknown:
        raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=unknown)
    return sorted(set(event_types))


def _with_secret(row: EndpointRow, secret: bytes) -> WebhookEndpointCreated:
    return WebhookEndpointCreated(**WebhookEndpointOut.from_row(row).model_dump(), secret=shown_secret(secret))


async def _seal(uow: UnitOfWork, endpoint_id: UUID, column: str, secret: bytes) -> bytes:
    place = SealAad(uow.tenant_id, _TABLE, endpoint_id, column)
    return (await service_runtime().keys().seal(uow.tenant_id, KeyPurpose.WEBHOOK_SECRET, secret, place)).dump()


async def _unseal(uow: UnitOfWork, endpoint_id: UUID, column: str, sealed: bytes) -> bytes:
    place = SealAad(uow.tenant_id, _TABLE, endpoint_id, column)
    keys = service_runtime().keys()
    return await keys.unseal(uow.tenant_id, KeyPurpose.WEBHOOK_SECRET, SealedBlob.load(sealed), place)


def _record(uow: UnitOfWork, row: EndpointRow, action: str, details: dict[str, object]) -> None:
    """نشانی در ممیزی نمی‌آید: بعضی سرویس‌ها کلید را در خود نشانی می‌گذارند."""
    uow.record_audit(
        AuditEntry(action=f"core.webhook_endpoint.{action}", resource_type=_TABLE, resource_id=row.id, details=details)
    )
