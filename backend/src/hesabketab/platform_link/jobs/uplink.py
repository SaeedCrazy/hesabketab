"""مشترک دسته‌ای `uplink`: رویدادهای یک مستأجر برای صفحهٔ کنترل (۰۱ §۵-۷؛ INV-OPS-14، RV-ARCH-06).

دسته دقیقاً از همان تحویل‌هایی ساخته می‌شود که پیش از ارسال برداشته شده‌اند. اگر صفحهٔ کنترل دسته را بپذیرد و COMMIT
این‌جا ناموفق شود، lease منقضی می‌شود و همان رویدادها دوباره می‌روند: یا با همان مجموعه و همان شناسه، یا در مجموعه‌ای
دیگر با شناسهٔ دیگر که صفحهٔ کنترل اقلام تکراری‌اش را با کلید هر قلم بی‌اثر می‌کند.

مستأجرها پشت سر هم فرستاده می‌شوند. lease مانده‌ها میان راه تمدید می‌شود تا صف جلویی تلاش آن‌ها را نسوزاند، و با
نخستین ارسال بی‌پاسخ، چرخه می‌ایستد و همهٔ مانده‌ها بی شمردن تلاش برمی‌گردند. رویدادی که شکل قراردادی ندارد تنها خودش
شکست می‌خورد، نه دستهٔ مستأجرش و نه بقیه.

فرستندهٔ واقعی (mTLS به صفحهٔ کنترل) هنوز وجود ندارد؛ تا آن زمان `uplink` در هیچ فرایندی اجرا نمی‌شود و تحویل‌هایش
`pending` می‌مانند.
"""

from __future__ import annotations

import asyncio
import base64
from collections import defaultdict
from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from typing import Protocol
from uuid import UUID

import structlog

from hesabketab.contracts.events import EventEnvelope
from hesabketab.contracts.uplink.v1 import SourceKind, UplinkBatch, uplink_batch_id
from hesabketab.kernel.canonical import jcs
from hesabketab.kernel.context import RequestContext, TenantRef, TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.events.store import ClaimedDelivery, DeliveryStore
from hesabketab.kernel.jobs.backoff import DELIVERY_BASE_S, DELIVERY_CAP_S, retry_delay
from hesabketab.kernel.jobs.failures import loggable
from hesabketab.kernel.jobs.loop import DATABASE_TROUBLE
from hesabketab.kernel.jobs.runner import Outcome, UowFactory
from hesabketab.kernel.jobs.tenants import TenantDirectory
from hesabketab.kernel.time.clock import Clock, SystemClock, utc_iso

__all__ = [
    "SUBSCRIBER",
    "UplinkDispatcher",
    "UplinkRejectedError",
    "UplinkRun",
    "UplinkSender",
    "UplinkSigner",
    "UplinkSource",
    "build_batch",
    "payload_digest",
]

SUBSCRIBER = "uplink"
CLAIM = 500
SEND_TIMEOUT = timedelta(seconds=5)
UNREACHABLE_CAP_S = 300  # صفحهٔ کنترل که برگشت، صف حداکثر پنج دقیقه بعد راه می‌افتد
_MAX_ATTEMPTS = 25
RENEW_SHARE = 1 / 3  # سهمی از lease که اگر گذشته باشد، مانده‌ها پیش از ارسال بعدی تمدید می‌شوند
UNREACHABLE = "uplink_unreachable"
UNENCODABLE = "uplink_event_unencodable"
FAILED = "uplink_failed"
log = structlog.get_logger("hesabketab.uplink")


class UplinkRejectedError(Exception):
    """صفحهٔ کنترل خود دسته را رد کرد (۴xx). `code` کد پایدار خطای آن است."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class UplinkSender(Protocol):
    async def send(self, batch: UplinkBatch) -> None:
        """با پاسخ 2xx برمی‌گردد. رد شدن دسته `UplinkRejectedError` است و هر خطای دیگر یعنی صفحهٔ کنترل در دسترس نبود."""


class UplinkSigner(Protocol):
    """کلید Ed25519 سلول یا نصب."""

    def sign(self, digest: bytes) -> bytes: ...


@dataclass(frozen=True, slots=True)
class UplinkSource:
    kind: SourceKind
    id: str


@dataclass(frozen=True, slots=True)
class UplinkRun:
    tenant_id: UUID
    batch_id: UUID | None  # None: دسته‌ای ساخته نشد
    outcome: Outcome
    done: frozenset[UUID] = frozenset()


def payload_digest(items: Sequence[object]) -> bytes:
    """`payload_sha256` دسته و همان چیزی که امضا می‌شود."""
    return sha256(jcs(list(items))).digest()


def build_batch(
    source: UplinkSource, tenant_id: UUID, events: Sequence[EventEnvelope], signer: UplinkSigner
) -> UplinkBatch:
    """`events` به ترتیب `event_seq`. ورودی یکسان همیشه همان بایت‌ها را می‌دهد."""
    if any(e.tenant_id != tenant_id for e in events):
        raise ValueError("an uplink batch carries events of one tenant only")
    items = tuple(e.model_dump(mode="json") for e in events)
    return UplinkBatch(
        batch_id=uplink_batch_id(tenant_id, "events", (e.id for e in events)),
        source_kind=source.kind,
        source_id=source.id,
        tenant_id=tenant_id,
        kind="events",
        items=items,
        signature=base64.b64encode(signer.sign(payload_digest(items))).decode(),
    )


def _encodable(event: EventEnvelope) -> bool:
    """عدد صحیح بزرگ‌تر از ۲^۵۳−۱ در JSON قراردادی (RFC 8785) جایی ندارد؛ پول و مقدار رشته‌اند."""
    try:
        jcs(event.model_dump(mode="json"))
    except (TypeError, ValueError, RecursionError):
        return False
    return True


class _CycleStoppedError(Exception):
    """ادامهٔ چرخه برای مستأجرهای بعدی هم بی‌نتیجه است."""

    def __init__(self, code: str, cause: Exception, batch_id: UUID | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.cause = cause
        self.batch_id = batch_id


class UplinkDispatcher:
    def __init__(
        self,
        store: DeliveryStore,
        tenants: TenantDirectory,
        sender: UplinkSender,
        signer: UplinkSigner,
        source: UplinkSource,
        *,
        cell_id: str,
        uow: UowFactory = unit_of_work,
        clock: Clock | None = None,
    ) -> None:
        self._store = store
        self._tenants = tenants
        self._sender = sender
        self._signer = signer
        self._source = source
        self._cell_id = cell_id
        self._uow = uow
        self._clock = clock or SystemClock()
        self._unreachable = 0  # شکست‌های پشت هم؛ فاصلهٔ تلاش بعدی را می‌سازد

    async def run_once(self) -> list[UplinkRun]:
        """یک برداشت؛ برای هر مستأجر یک دسته."""
        loop = asyncio.get_running_loop()
        renewed_at = loop.time()
        claimed = await self._store.claim([SUBSCRIBER], limit=CLAIM, per_tenant=CLAIM)
        by_tenant: defaultdict[UUID, list[ClaimedDelivery]] = defaultdict(list)
        for delivery in claimed:
            by_tenant[delivery.tenant_id].append(delivery)
        runs: list[UplinkRun] = []
        waiting = dict(by_tenant)
        while waiting:
            if loop.time() - renewed_at > self._store.lease.total_seconds() * RENEW_SHARE:
                renewed_at = loop.time()
                waiting, lost = await self._renew(waiting)
                runs += lost
                if not waiting:
                    break
            tenant_id, deliveries = next(iter(waiting.items()))
            del waiting[tenant_id]
            try:
                runs.append(await self._dispatch(tenant_id, deliveries))
            except _CycleStoppedError as stopped:
                waiting = {tenant_id: deliveries, **waiting}
                return runs + await self._put_back(waiting, stopped)
        return runs

    async def _renew(
        self, waiting: Mapping[UUID, list[ClaimedDelivery]]
    ) -> tuple[dict[UUID, list[ClaimedDelivery]], list[UplinkRun]]:
        """فقط تحویلی فرستاده می‌شود که هنوز مال همین برداشت است؛ دستهٔ پس از پایان lease را کارگر دیگری هم می‌فرستد."""
        held: defaultdict[UUID, list[ClaimedDelivery]] = defaultdict(list)
        for delivery in await self._store.renew([d for group in waiting.values() for d in group]):
            held[delivery.tenant_id].append(delivery)
        return dict(held), [UplinkRun(t, None, Outcome.LOST) for t in waiting if t not in held]

    async def _dispatch(self, tenant_id: UUID, deliveries: Sequence[ClaimedDelivery]) -> UplinkRun:
        batch_id: UUID | None = None
        try:
            async with self._store.begin() as conn:
                tenant = await self._tenants.find(conn, tenant_id, cell_id=self._cell_id)
                limits = await self._tenants.delivery_limits(conn)
            if tenant is None or tenant.status is TenantStatus.ARCHIVED:
                return UplinkRun(tenant_id, None, Outcome.LOST)
            limit = limits.get(SUBSCRIBER, _MAX_ATTEMPTS)
            async with self._uow(self._context(tenant, deliveries[0].event_id), TxMode.READ) as uow:
                events = await self._store.events(uow, [d.event_id for d in deliveries])
            broken = {e.id for e in events if not _encodable(e)}
            if broken:
                bad = [d for d in deliveries if d.event_id in broken]
                refused = await self._refuse(tenant, bad, UNENCODABLE, limit)
                deliveries = [d for d in deliveries if d.event_id not in broken]
                if not deliveries:
                    return UplinkRun(tenant_id, None, refused)
            try:
                batch = build_batch(self._source, tenant_id, [e for e in events if e.id not in broken], self._signer)
            except Exception as exc:  # کلید یا تنظیم همین فرایند خراب است، نه رویدادها
                log.exception("uplink_batch_failed", tenant_id=str(tenant_id), exc_info=loggable(exc))
                raise _CycleStoppedError(FAILED, exc) from exc
            batch_id = batch.batch_id
            try:
                async with asyncio.timeout(SEND_TIMEOUT.total_seconds()):
                    await self._sender.send(batch)
            except UplinkRejectedError as exc:
                log.error("uplink_rejected", batch_id=str(batch_id), tenant_id=str(tenant_id), code=exc.code)
                return UplinkRun(tenant_id, batch_id, await self._refuse(tenant, deliveries, exc.code, limit))
            except Exception as exc:
                log.warning("uplink_unreachable", batch_id=str(batch_id), error=type(exc).__name__)
                raise _CycleStoppedError(UNREACHABLE, exc, batch_id) from exc
            self._unreachable = 0
            async with self._write(tenant, deliveries) as uow:
                done = await self._store.done(uow, deliveries)
        except DATABASE_TROUBLE:  # پس از پایان lease همان رویدادها دوباره می‌روند
            log.warning("uplink_settlement_failed", batch_id=str(batch_id), tenant_id=str(tenant_id), exc_info=True)
            return UplinkRun(tenant_id, batch_id, Outcome.LOST)
        return UplinkRun(tenant_id, batch_id, Outcome.SUCCEEDED if done else Outcome.LOST, frozenset(done))

    async def _put_back(
        self, waiting: Mapping[UUID, Sequence[ClaimedDelivery]], stopped: _CycleStoppedError
    ) -> list[UplinkRun]:
        """قطعی صفحهٔ کنترل تلاش حساب نمی‌شود؛ وگرنه قطعی چندروزه رویدادهای سالم را `dead` می‌کرد."""
        self._unreachable += 1
        delay = retry_delay(self._unreachable, base_s=DELIVERY_BASE_S, cap_s=UNREACHABLE_CAP_S)
        detail = self._detail(stopped.code) | {"error": type(stopped.cause).__name__}
        everything = [d for group in waiting.values() for d in group]
        returned = await self._store.put_back(everything, error=detail, delay=delay)
        log.warning(
            "uplink_paused", code=stopped.code, failures=self._unreachable, tenants=len(waiting), events=len(returned)
        )
        first = next(iter(waiting))
        return [
            UplinkRun(
                tenant_id,
                stopped.batch_id if tenant_id == first else None,
                Outcome.PAUSED if any(d.event_id in returned for d in group) else Outcome.LOST,
            )
            for tenant_id, group in waiting.items()
        ]

    async def _refuse(self, tenant: TenantRef, deliveries: Sequence[ClaimedDelivery], code: str, limit: int) -> Outcome:
        """عیب خود رویدادها یا دسته است: تلاش شمرده می‌شود و پس از سقف مشترک، `dead`."""
        exhausted = [d for d in deliveries if d.attempts >= limit]
        again = [d for d in deliveries if d.attempts < limit]
        settled: set[UUID] = set()
        async with self._write(tenant, deliveries) as uow:
            if again:
                delay = retry_delay(max(d.attempts for d in again), base_s=DELIVERY_BASE_S, cap_s=DELIVERY_CAP_S)
                settled |= await self._store.settle(uow, again, dead=False, error=self._detail(code), delay=delay)
            if exhausted:
                settled |= await self._store.settle(uow, exhausted, dead=True, error=self._detail(code))
        if not settled:
            return Outcome.LOST
        if code == UNENCODABLE:
            log.error(code, tenant_id=str(tenant.tenant_id), event_ids=[str(i) for i in settled])
        return Outcome.RETRY if again else Outcome.DEAD

    def _write(
        self, tenant: TenantRef, deliveries: Sequence[ClaimedDelivery]
    ) -> AbstractAsyncContextManager[UnitOfWork]:
        """نوشتن پایان همهٔ دسته. در مستأجر غیرفعال، حصار پایگاه داده یک تحویل در حال اجرای همین برداشت را می‌خواهد و
        سپس نوشتن در `core.outbox_delivery` را می‌پذیرد.
        """
        first = deliveries[0]
        scope = WriteScope.delivery(first.event_id, SUBSCRIBER, first.owner)
        return self._uow(self._context(tenant, first.event_id), TxMode.WRITE, write_scope=scope)

    @staticmethod
    def _context(tenant: TenantRef, event_id: UUID) -> RequestContext:
        return RequestContext.system(tenant, request_id=f"uplink-{event_id}")

    def _detail(self, code: str) -> dict[str, str]:
        return {"code": code, "worker": self._store.worker, "at": utc_iso(self._clock.now())}
