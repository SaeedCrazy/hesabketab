"""رله‌گر outbox: هر تحویل را به handler مشترکش می‌رساند (۰۱ §۵-۷؛ INV-OBX-01، INV-OBX-02، INV-OPS-02).

`done` در همان تراکنش اثر handler ثبت می‌شود. ترتیب هر aggregate برای مشترک `ordered` کار `core.outbox_claim` است؛
این‌جا فقط این مهم است که تحویل `dead` خودبه‌خود زنده نمی‌شود و رویدادهای بعدی همان aggregate را نگه می‌دارد.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

import structlog

from hesabketab.kernel.context import RequestContext, TenantRef, TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db.retry import run_with_retry
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.events.store import ClaimedDelivery, DeliveryStore
from hesabketab.kernel.events.subscribers import NoHandlerError, SubscriberRegistry
from hesabketab.kernel.jobs.backoff import DELIVERY_BASE_S, DELIVERY_CAP_S, retry_delay
from hesabketab.kernel.jobs.failures import loggable
from hesabketab.kernel.jobs.loop import DATABASE_TROUBLE, is_cancelled, poll
from hesabketab.kernel.jobs.runner import LeaseLostError, Outcome, UowFactory, is_pause, problem_code
from hesabketab.kernel.jobs.spec import JobFailed, Retryable
from hesabketab.kernel.jobs.tenants import TenantDirectory
from hesabketab.kernel.jobs.wake import Wake
from hesabketab.kernel.time.clock import Clock, SystemClock, utc_iso

__all__ = ["DeliveryRun", "Relay", "run_relay_once"]

CONCURRENCY = 8
# بدترین حالت: سه نوبت دستور ۱۵ ثانیه‌ای پشت هم، کمتر از lease شصت ثانیه‌ای
_BATCH = CONCURRENCY * 3
DEFAULT_MAX_ATTEMPTS = 25
log = structlog.get_logger("hesabketab.outbox")


@dataclass(frozen=True, slots=True)
class DeliveryRun:
    delivery: ClaimedDelivery
    outcome: Outcome


class Relay:
    def __init__(
        self,
        store: DeliveryStore,
        subscribers: SubscriberRegistry,
        tenants: TenantDirectory,
        *,
        cell_id: str,
        wake: Wake | None = None,
        uow: UowFactory = unit_of_work,
        clock: Clock | None = None,
    ) -> None:
        self._store = store
        self._subscribers = subscribers
        self._tenants = tenants
        self._cell_id = cell_id
        self._event = (wake or Wake()).event()
        self._uow = uow
        self._clock = clock or SystemClock()
        self._turn = 0

    async def run(self, stop: asyncio.Event) -> None:
        """پس از `stop` دستهٔ در دست تمام می‌شود؛ هر تحویل کوتاه است و تراکنش خودش را دارد."""

        async def step() -> bool:
            return bool(await self.run_once(limit=_BATCH))

        if self._subscribers.names:
            await poll("relay", step, event=self._event, stop=stop)
        else:  # پایان زودهنگام یک بخش، همهٔ فرایند کارگر را خاموش می‌کند
            await stop.wait()

    async def run_once(self, *, limit: int = 100) -> list[DeliveryRun]:
        """یک برداشت و رساندن همان‌ها."""
        claimed = await self._claim(limit)
        if not claimed:
            return []
        async with self._store.begin() as conn:
            limits = await self._tenants.delivery_limits(conn)
        gate = asyncio.Semaphore(CONCURRENCY)

        async def one(delivery: ClaimedDelivery) -> DeliveryRun:
            async with gate:
                return DeliveryRun(delivery, await self._deliver(delivery, limits))

        return list(await asyncio.gather(*(one(d) for d in claimed)))

    async def _claim(self, limit: int) -> list[ClaimedDelivery]:
        """نیمی از دسته مال مشترکی است که نوبتش رسیده و بقیه مال همه.

        `core.outbox_claim` مشترک‌ها را به ترتیب نام پر می‌کند؛ بی این نوبت، مشترکی با صف همیشه پر بقیه را معطل می‌کرد.
        """
        names = self._subscribers.names
        if len(names) < 2 or limit < 2:  # noqa: PLR2004 — چیزی برای تقسیم نیست
            return await self._store.claim(names, limit=limit)
        self._turn = (self._turn + 1) % len(names)
        first = await self._store.claim([names[self._turn]], limit=limit // 2)
        try:
            return first + await self._store.claim(names, limit=limit - len(first))
        except DATABASE_TROUBLE:
            if not first:
                raise
            return first  # lease این‌ها گرفته شده است

    # ---------------------------------------------------------------- یک تحویل

    async def _deliver(self, delivery: ClaimedDelivery, limits: Mapping[str, int]) -> Outcome:
        try:
            tenant, allowed = await self._look_up(delivery)
            if tenant is None:
                return Outcome.LOST
            if not allowed:
                return await self._settle(delivery, tenant, Outcome.PAUSED, code=f"tenant_{tenant.status}")
            failure = await self._handle(delivery, tenant)
            if isinstance(failure, LeaseLostError):
                log.warning("delivery_lease_lost", event_id=str(delivery.event_id), subscriber=delivery.subscriber)
                return Outcome.LOST
            if failure is not None:
                return await self._settle_failure(delivery, failure, limits)
        except DATABASE_TROUBLE:  # ثبت نتیجه ممکن نشد؛ پس از پایان lease درو برمی‌گرداند
            log.warning("delivery_settlement_failed", event_id=str(delivery.event_id), exc_info=True)
            return Outcome.LOST
        return Outcome.SUCCEEDED

    async def _handle(self, delivery: ClaimedDelivery, tenant: TenantRef) -> BaseException | None:
        """شکست handler برمی‌گردد تا یک گذار ثبت‌شده شود؛ فقط لغو خود رله‌گر بالا می‌رود."""
        try:
            await run_with_retry(lambda: self._attempt(delivery, tenant), retry_safe=True)
        except asyncio.CancelledError as exc:
            if is_cancelled():
                raise
            return exc
        except Exception as exc:  # noqa: BLE001 — تراکنش handler برگشته است
            return exc
        return None

    async def _look_up(self, delivery: ClaimedDelivery) -> tuple[TenantRef | None, bool]:
        async with self._store.begin() as conn:
            tenant = await self._tenants.find(conn, delivery.tenant_id, cell_id=self._cell_id)
            if tenant is None:
                return None, False
            allowed = await self._store.subscriber_allowed(conn, delivery.subscriber, tenant.status.value)
            return tenant, allowed

    def _context(self, delivery: ClaimedDelivery, tenant: TenantRef) -> RequestContext:
        return RequestContext.system(tenant, request_id=f"event-{delivery.event_id}")

    @staticmethod
    def _scope(delivery: ClaimedDelivery) -> WriteScope:
        return WriteScope.delivery(delivery.event_id, delivery.subscriber, delivery.owner)

    async def _attempt(self, delivery: ClaimedDelivery, tenant: TenantRef) -> None:
        context, scope = self._context(delivery, tenant), self._scope(delivery)
        async with self._uow(context, TxMode.WRITE, write_scope=scope) as uow:
            if not await self._store.lock(uow, delivery):
                raise LeaseLostError
            [event] = await self._store.events(uow, [delivery.event_id])
            await self._subscribers.handler(delivery.subscriber, event.type)(uow, event)

            async def complete() -> None:
                if not await self._store.done(uow, [delivery]):
                    raise LeaseLostError

            uow.on_complete(complete)

    async def _settle_failure(
        self, delivery: ClaimedDelivery, exc: BaseException, limits: Mapping[str, int]
    ) -> Outcome:
        tenant, allowed = await self._look_up(delivery)
        if tenant is None:
            return Outcome.LOST
        if is_pause(exc) and not allowed:
            return await self._settle(delivery, tenant, Outcome.PAUSED, code=f"tenant_{tenant.status}")
        code = "delivery_handler_unknown" if isinstance(exc, NoHandlerError) else problem_code(exc)
        # شکست تجاری (`JobFailed`) با تکرار درست نمی‌شود؛ مشترک `ordered` هم باید همان لحظه خبر بدهد که ایستاده است
        params = exc.params if isinstance(exc, JobFailed) else {}
        last = isinstance(exc, JobFailed) or delivery.attempts >= limits.get(delivery.subscriber, DEFAULT_MAX_ATTEMPTS)
        level = log.error if last else log.warning
        level(
            "delivery_dead" if last else "delivery_attempt_failed",
            event_id=str(delivery.event_id),
            subscriber=delivery.subscriber,
            attempt=delivery.attempts,
            code=code,
            exc_info=loggable(exc),
        )
        asked = exc.after if isinstance(exc, Retryable) else None
        delay = asked or retry_delay(delivery.attempts, base_s=DELIVERY_BASE_S, cap_s=DELIVERY_CAP_S)
        outcome = Outcome.DEAD if last else Outcome.RETRY
        error = {"error": type(exc).__name__} | ({"params": params} if params else {})
        return await self._settle(delivery, tenant, outcome, code=code, more=error, delay=delay)

    async def _settle(
        self,
        delivery: ClaimedDelivery,
        tenant: TenantRef,
        outcome: Outcome,
        *,
        code: str,
        more: Mapping[str, Any] | None = None,
        delay: timedelta = timedelta(0),
    ) -> Outcome:
        if tenant.status is TenantStatus.ARCHIVED:
            return Outcome.LOST  # فقط درو با hk_dispatcher در مستأجر بایگانی‌شده می‌نویسد
        detail = {
            "code": code,
            "worker": self._store.worker,
            "at": utc_iso(self._clock.now()),
            "attempt": delivery.attempts,
        } | dict(more or {})
        context, scope = self._context(delivery, tenant), self._scope(delivery)

        async def settle() -> set[UUID]:
            async with self._uow(context, TxMode.WRITE, write_scope=scope) as uow:
                return await self._store.settle(
                    uow,
                    [delivery],
                    dead=outcome is Outcome.DEAD,
                    error=detail,
                    delay=delay,
                    refund=outcome is Outcome.PAUSED,
                )

        return outcome if await run_with_retry(settle, retry_safe=True) else Outcome.LOST


async def run_relay_once(relay: Relay, *, limit: int = 100) -> list[DeliveryRun]:
    """گردانندهٔ قطعی آزمون: یک برداشت و رساندن همان‌ها، بی حلقه و بی انتظار."""
    return await relay.run_once(limit=limit)
