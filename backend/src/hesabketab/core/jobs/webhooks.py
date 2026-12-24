"""فرستادن رویداد به مقصدهای webhook (۰۱ §۵-۱۰؛ INV-OBX-03، INV-API-10).

مشترک `core.webhooks` برای هر مقصد فعالِ منطبق یک `webhook_delivery` و یک کار می‌سازد. payload کار فقط شناسهٔ تحویل است.
هر تلاش کار خودش را دارد؛ پیش از تماس تحویل `running` می‌شود، پس دو کار یک پیام را هم‌زمان نمی‌فرستند. کارگری که میان
راه کشته شود همان پیام را با همان `webhook-id` دوباره می‌فرستد و گیرنده تکرار را از روی آن می‌شناسد.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import func

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events import EventEnvelope
from hesabketab.contracts.events.core import WebhookEndpointDisabled, WebhookEndpointTested
from hesabketab.core.api.notifications import NotificationService, ResourceRef
from hesabketab.core.domain.webhooks import FAILING_LIMIT, ROUND, event_body, next_wait, shown_host, signed_headers
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.core.infra.webhooks import DueDelivery, EndpointRow, WebhookRepository
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.jobs import JobContext, JobQueue, JobResult, JobSpec, QueueName
from hesabketab.kernel.outbound.client import OutboundError
from hesabketab.kernel.outbound.policy import EgressDeniedError
from hesabketab.kernel.security.keys import KeyManagerError, KeyPurpose, SealAad, SealedBlob
from hesabketab.kernel.time.clock import SystemClock

__all__ = ["WEBHOOK_DELIVER", "DeliverIn", "DeliverJob", "fan_out", "send_soon"]

log = structlog.get_logger(__name__)
FAILING = "failing_7d"
_LEASE = timedelta(minutes=2)  # تماس حداکثر ده ثانیه است
_PAUSED_CHECK = timedelta(hours=24)
_SECRETS = ("secret_sealed", "secret_prev_sealed")


class DeliverIn(Dto):
    delivery_id: UUID


@dataclass(frozen=True, slots=True)
class _Message:
    tenant_id: UUID
    delivery_id: UUID
    endpoint_id: UUID
    event_id: UUID
    url: str = field(repr=False)
    allow_private_network: bool
    body: bytes = field(repr=False)
    secrets: tuple[tuple[str, bytes], ...] = field(repr=False)  # ستون و مهرشدهٔ آن
    attempts: int


@dataclass(frozen=True, slots=True)
class _Answer:
    status: int | None = None
    ms: int | None = None
    error: str | None = None  # کد؛ متن پاسخ گیرنده هیچ‌جا نمی‌ماند
    ours: bool = False  # تقصیر گیرنده نیست و پای او نوشته نمی‌شود


class DeliverJob:
    """`TwoPhaseJob`: هیچ تراکنشی منتظر سرور گیرنده نمی‌ماند."""

    def __init__(self) -> None:
        self._rows = WebhookRepository()

    async def prepare(self, uow: UnitOfWork, payload: DeliverIn, job: JobContext) -> _Message | None:
        delivery = await self._rows.lock_delivery(uow, payload.delivery_id)
        if delivery is None or not _may_start(delivery, str(job.job_id)):
            return None
        endpoint = await self._rows.endpoint(uow, delivery.endpoint_id)
        event = await self._rows.event(uow, delivery.event_id)
        if endpoint is None or event is None or endpoint.status == "disabled":
            await self._close(uow, delivery.id, "endpoint_disabled")
            return None
        if endpoint.status == "paused":
            await self._hold(uow, delivery)
            return None
        await self._rows.start(uow, delivery, str(job.job_id), _LEASE)
        return _Message(
            tenant_id=uow.tenant_id,
            delivery_id=delivery.id,
            endpoint_id=endpoint.id,
            event_id=event.id,
            url=endpoint.url,
            allow_private_network=endpoint.allow_private_network,
            body=event_body(
                id=event.id,
                type=event.event_type,
                api_version=endpoint.api_version,
                created_at=event.occurred_at,
                tenant_id=uow.tenant_id,
                company_id=event.company_id,
                data=event.payload,
            ),
            secrets=_valid_secrets(endpoint, SystemClock().now()),
            attempts=delivery.attempts + 1,
        )

    async def _hold(self, uow: UnitOfWork, delivery: DueDelivery) -> None:
        """مقصد موقتاً خاموش است: تلاشی شمرده نمی‌شود و روشن شدنش همین تحویل را فوری می‌فرستد. هفت روز بعد رها می‌شود تا
        ردیف و رویدادش برای همیشه نمانند."""
        now = SystemClock().now()
        if delivery.created_at <= now - FAILING_LIMIT:
            await self._close(uow, delivery.id, "endpoint_paused")
        else:
            await self._later(uow, delivery.id, now + _PAUSED_CHECK, None)

    async def _close(self, uow: UnitOfWork, delivery_id: UUID, reason: str) -> None:
        await self._rows.update_delivery(uow, delivery_id, {"status": "dead", "last_error": reason, **_FREE})

    async def _later(self, uow: UnitOfWork, delivery_id: UUID, at: datetime, error: str | None) -> None:
        values = {"status": "pending", "next_attempt_at": at, **_FREE} | ({"last_error": error} if error else {})
        await self._rows.update_delivery(uow, delivery_id, values)
        await _enqueue(uow, delivery_id, at)

    # ------------------------------------------------------------ تماس

    async def call(self, prepared: _Message, job: JobContext) -> _Answer:
        runtime = service_runtime()
        try:
            keys = [await self._secret(prepared, column, sealed) for column, sealed in prepared.secrets]
        except KeyManagerError as exc:
            log.error("webhook_secret_unreadable", endpoint_id=str(prepared.endpoint_id), reason=type(exc).__name__)
            return _Answer(error="secret_unreadable", ours=True)
        headers = signed_headers(str(prepared.event_id), SystemClock().now(), prepared.body, keys)
        client = runtime.webhook_client(prepared.tenant_id, allow_private_network=prepared.allow_private_network)
        started = time.monotonic()
        try:
            response = await client.request("POST", prepared.url, headers=headers, content=prepared.body)
        except EgressDeniedError:
            return _Answer(error="address_refused")
        except OutboundError:
            return _Answer(ms=_elapsed(started), error="unreachable")
        except Exception as exc:  # noqa: BLE001 — خطای خود ما؛ بی این، کار می‌مُرد و تحویل در «running» می‌ماند
            log.error("webhook_sender_fault", endpoint_id=str(prepared.endpoint_id), reason=type(exc).__name__)
            return _Answer(error="internal", ours=True)
        return _Answer(response.status, _elapsed(started), None if response.ok else f"http_{response.status}")

    @staticmethod
    async def _secret(prepared: _Message, column: str, sealed: bytes) -> bytes:
        place = SealAad(prepared.tenant_id, "core.webhook_endpoint", prepared.endpoint_id, column)
        keys = service_runtime().keys()
        return await keys.unseal(prepared.tenant_id, KeyPurpose.WEBHOOK_SECRET, SealedBlob.load(sealed), place)

    # ------------------------------------------------------------ نتیجه

    async def finish(
        self, uow: UnitOfWork, payload: DeliverIn, prepared: _Message, result: _Answer, job: JobContext
    ) -> JobResult:
        # حالت عادی هیچ نوشتنی روی مقصد ندارد و تحویل‌های هم‌زمان منتظر هم نمی‌مانند؛ وگرنه قفل مقصد پیش از قفل تحویل است
        endpoint, wait = await self._rows.endpoint(uow, prepared.endpoint_id), next_wait(prepared.attempts)
        well = result.error is None and endpoint is not None and endpoint.failure_streak == 0
        calm = well or (result.ours and wait is not None)
        if not calm:
            endpoint = await self._rows.endpoint(uow, prepared.endpoint_id, lock=True)
        delivery = await self._rows.lock_delivery(uow, prepared.delivery_id)
        if delivery is None or delivery.status != "running" or delivery.lease_owner != str(job.job_id):
            return {"outcome": "superseded"}
        if endpoint is not None and not calm and not result.ours:
            endpoint = await self._judge(uow, endpoint, prepared, result)
        seen = {"last_response_status": result.status, "last_response_ms": result.ms}
        await self._rows.update_delivery(uow, delivery.id, seen)
        if result.error is None:
            done = {"status": "succeeded", "succeeded_at": func.now(), "last_error": None, **_FREE}
            await self._rows.update_delivery(uow, delivery.id, done)
            return {"outcome": "succeeded"}
        if wait is None or endpoint is None or endpoint.status == "disabled":
            await self._close(uow, delivery.id, result.error)
            if endpoint is not None and endpoint.first_failure_at and await self._rows.is_quiet(uow, endpoint.id):
                # دیگر پیامی در راه نیست، پس شکست بعدی، هر وقت باشد، دنبالهٔ این هفته نیست
                await self._rows.update_endpoint(uow, endpoint.id, {"first_failure_at": None})
            return {"outcome": "dead", "error": result.error}
        await self._later(uow, delivery.id, SystemClock().now() + wait, result.error)
        return {"outcome": "retry", "error": result.error}

    async def _judge(self, uow: UnitOfWork, endpoint: EndpointRow, sent: _Message, result: _Answer) -> EndpointRow:
        """نتیجه به حساب مقصد: موفقیت شمارش را صفر و هفت روز شکست پیوسته آن را خاموش می‌کند.

        پیامی که همهٔ تلاش‌هایش را بی یک موفقیتِ دیگر در میان از دست داده هم همان هفت روز است: تلاش بعدی‌ای نیست که منتظرش
        بمانیم، و مقصدی که فقط یک رویداد گرفته هرگز خاموش نمی‌شد."""
        if endpoint.status == "disabled" or endpoint.url != sent.url:  # نتیجهٔ نشانی پیشین پای نشانی تازه نیست
            return endpoint
        if result.error is None:
            fresh = {"failure_streak": 0, "first_failure_at": None}
            return await self._rows.update_endpoint(uow, endpoint.id, fresh)
        now = SystemClock().now()
        since = endpoint.first_failure_at or now
        counted: dict[str, Any] = {"failure_streak": endpoint.failure_streak + 1, "first_failure_at": since}
        if since > now - (ROUND if next_wait(sent.attempts) is None else FAILING_LIMIT):
            return await self._rows.update_endpoint(uow, endpoint.id, counted)
        off = {**counted, "status": "disabled", "disabled_reason": FAILING}
        endpoint = await self._rows.update_endpoint(uow, endpoint.id, off)
        await self._announce(uow, endpoint)
        return endpoint

    async def _announce(self, uow: UnitOfWork, endpoint: EndpointRow) -> None:
        dropped = await self._rows.give_up(uow, endpoint.id, "endpoint_disabled")
        uow.record_event(
            WebhookEndpointDisabled(endpoint_id=endpoint.id, reason=FAILING),
            aggregate_type="core.webhook_endpoint",
            aggregate_id=endpoint.id,
        )
        uow.record_audit(
            AuditEntry(
                action="core.webhook_endpoint.disabled",
                resource_type="core.webhook_endpoint",
                resource_id=endpoint.id,
                reason=FAILING,
                details={"failures": endpoint.failure_streak, "dropped_deliveries": dropped},
            )
        )
        await NotificationService().notify_owners(
            uow,
            category="core.system",
            template_code="core.webhook_disabled",
            params={"host": shown_host(endpoint.url), "failures": endpoint.failure_streak},
            resource=ResourceRef("core.webhook_endpoint", endpoint.id),
            dedupe_key=f"core.webhook_disabled:{endpoint.id}:{endpoint.row_version}",
        )


_FREE = {"lease_owner": None, "lease_expires_at": None}


def _may_start(delivery: DueDelivery, job_id: str) -> bool:
    """تحویل سررسیدشده، یا تحویلی که اجرای کشته‌شدهٔ پیشین نیمه‌کاره گذاشته است."""
    if delivery.status == "pending":
        return delivery.is_due
    return delivery.status == "running" and (delivery.lease_owner == job_id or not delivery.is_leased)


def _valid_secrets(endpoint: EndpointRow, now: datetime) -> tuple[tuple[str, bytes], ...]:
    current = (_SECRETS[0], endpoint.secret_sealed)
    expires = endpoint.secret_prev_expires_at
    if endpoint.secret_prev_sealed is None or expires is None or expires <= now:
        return (current,)
    return current, (_SECRETS[1], endpoint.secret_prev_sealed)


def _elapsed(started: float) -> int:
    return round((time.monotonic() - started) * 1000)


WEBHOOK_DELIVER = JobSpec(
    kind="core.webhook.deliver", queue=QueueName.WEBHOOK, payload_model=DeliverIn, handler=DeliverJob()
)


async def _enqueue(uow: UnitOfWork, delivery_id: UUID, at: datetime | None) -> None:
    """کلید هر نوبت جداست، چون کار همین نوبت هنوز در حال اجراست. کار مانده از نوبت پیشین تحویل را سررسیدنشده می‌بیند."""
    turn = "now" if at is None else str(int(at.timestamp()))
    await JobQueue().enqueue(
        uow, WEBHOOK_DELIVER, DeliverIn(delivery_id=delivery_id), run_after=at, dedupe_key=f"whk:{delivery_id}:{turn}"
    )


async def send_soon(uow: UnitOfWork, delivery_id: UUID) -> None:
    await _enqueue(uow, delivery_id, None)


async def fan_out(uow: UnitOfWork, event: EventEnvelope) -> None:
    """مشترک `core.webhooks`. رویدادی که دوباره برسد تحویل دوم نمی‌سازد. پیام آزمایشی تحویل خودش را همراه دارد."""
    if event.type == WebhookEndpointTested.EVENT_TYPE:
        return
    rows = WebhookRepository()
    endpoints: Sequence[UUID] = await rows.matching(uow, event.type)
    for delivery_id in await rows.add_deliveries(uow, event.id, endpoints):
        await send_soon(uow, delivery_id)
