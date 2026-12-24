"""مرکز اعلان یک فرایند: انتشار، اشتراک هر اتصال و پاسخ `text/event-stream`."""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from collections import defaultdict
from collections.abc import AsyncIterator, Collection, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import override
from uuid import UUID

import structlog
from starlette.responses import Response
from starlette.types import Message, Receive, Scope, Send

from hesabketab.kernel.canonical import canonical_json
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.sse.broker import CONNECTION_TTL_S, BrokerDownError, LocalBroker, SseBroker
from hesabketab.kernel.sse.model import EventId, SseEvent, SseMessage

__all__ = ["SseHub", "SseResponse", "Subscription", "configure_sse_hub", "current_sse_hub"]

HEARTBEAT_S = 25.0
# پس از این مدت اتصال بسته و با `Last-Event-ID` از نو باز می‌شود؛ نشست لغوشده و مجوز پس‌گرفته همان‌جا شناخته می‌شود
LIFETIME_S = 300.0
STALL_S = 10.0  # کلاینتی که این مدت هیچ نمی‌خواند رفته حساب می‌شود؛ وگرنه نه عمر اتصال و نه خاموشی فرایند به او می‌رسد
_QUEUE = 200
_RETRY_MS = 3000
_RESYNC = b"event: resync\ndata: {}\n\n"
_PING = b": ping\n\n"
log = structlog.get_logger("hesabketab.sse")


@dataclass(eq=False, slots=True)
class Subscription:
    """صف یک اتصال. `None` در صف یعنی پایان؛ کلاینت خودش دوباره وصل می‌شود."""

    tenant_id: UUID
    user_id: UUID
    topics: frozenset[str]
    queue: asyncio.Queue[bytes | None] = field(default_factory=lambda: asyncio.Queue(maxsize=_QUEUE))
    held: list[SseMessage] | None = field(default_factory=list)  # تا پایان بازپخش، پیام تازه این‌جا می‌ماند

    def offer(self, message: SseMessage) -> None:
        if message.topic not in self.topics or message.event.user_id not in {None, self.user_id}:
            return
        if self.held is not None:
            self.held.append(message)
        else:
            self.put(message.encode())

    def replay(self, backlog: Sequence[SseMessage]) -> None:
        """پیام‌های جامانده و سپس آن‌هایی که وسط خواندن بافر رسیدند؛ به ترتیب و بی تکرار."""
        held, self.held = self.held or [], None
        replayed = {m.id for m in backlog}
        for message in [*backlog, *(m for m in held if m.id not in replayed)]:
            self.offer(message)

    def put(self, chunk: bytes) -> None:
        if self.queue.qsize() >= _QUEUE - 1:  # کلاینت کند؛ جای آخر برای پایان می‌ماند
            self.close()
            return
        self.queue.put_nowait(chunk)

    def close(self) -> None:
        with contextlib.suppress(asyncio.QueueFull):
            self.queue.put_nowait(None)


class SseHub:
    def __init__(self, broker: SseBroker | None = None) -> None:
        self._broker = broker if broker is not None else LocalBroker()
        self._fallback = LocalBroker()  # تا Valkey برگردد، اتصال‌های همین فرایند از کار نمی‌افتند
        self._subscriptions: defaultdict[UUID, set[Subscription]] = defaultdict(set)
        self._closing = False

    async def publish(self, tenant_id: UUID, topic: str, event: SseEvent) -> None:
        """بهترین‌تلاش و همیشه پس از COMMIT (`uow.run_after_commit`)."""
        try:
            await self._broker.publish(tenant_id, topic, event)
        except BrokerDownError as exc:
            log.warning("sse_publish_degraded", error=str(exc))
            await self._fallback.publish(tenant_id, topic, event)

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        """گوش دادن به پخش‌کننده در زمان زندگی فرایند."""
        listeners = [
            asyncio.create_task(broker.run(self._deliver, self.resync), name="sse")
            for broker in (self._broker, self._fallback)
        ]
        await asyncio.sleep(0)
        try:
            yield
        finally:
            self.close()
            for task in listeners:
                task.cancel()
            await asyncio.gather(*listeners, return_exceptions=True)

    async def aclose(self) -> None:
        """برای فرایندی که فقط منتشر می‌کند (کارگر) و `running` ندارد."""
        await self._broker.aclose()

    def _all(self) -> list[Subscription]:
        return [s for group in self._subscriptions.values() for s in group]

    def _deliver(self, message: SseMessage) -> None:
        for subscription in tuple(self._subscriptions.get(message.tenant_id, ())):
            subscription.offer(message)

    def resync(self) -> None:
        """پیام‌هایی شاید گم شده باشند: هر کلاینت همهٔ داده‌های باز خود را از نو می‌خواند."""
        for subscription in self._all():
            subscription.put(_RESYNC)

    def close(self) -> None:
        """همهٔ اتصال‌ها را می‌بندد (خاموشی فرایند)؛ وگرنه سرور تا رفتن آخرین کلاینت منتظر می‌ماند."""
        self._closing = True
        for subscription in self._all():
            subscription.close()

    @asynccontextmanager
    async def subscribe(
        self, tenant_id: UUID, user_id: UUID, topics: Collection[str], *, last_event_id: str | None = None
    ) -> AsyncIterator[Subscription]:
        """یک اتصال با بازپخش پیام‌های پس از `last_event_id`. اتصال چهارم هم‌زمان یک کاربر رد می‌شود."""
        if self._closing:
            raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE, headers={"Retry-After": "2"})
        user, connection = f"{tenant_id}:{user_id}", secrets.token_hex(8)
        broker = await self._acquire(user, connection)
        subscription = Subscription(tenant_id, user_id, frozenset(topics))
        renewal = asyncio.create_task(self._renew(broker, user, connection))
        self._subscriptions[tenant_id].add(subscription)
        try:
            backlog = await self._backlog(tenant_id, last_event_id) if last_event_id is not None else []
            if backlog is None:
                subscription.put(_RESYNC)
            subscription.replay(backlog or [])
            yield subscription
        finally:
            renewal.cancel()
            self._subscriptions[tenant_id].discard(subscription)
            if not self._subscriptions[tenant_id]:
                del self._subscriptions[tenant_id]
            await broker.release(user, connection)

    async def _acquire(self, user: str, connection: str) -> SseBroker:
        """پخش‌کننده‌ای که جای اتصال را داد؛ بی Valkey هر فرایند جدا می‌شمارد."""
        broker = self._broker
        try:
            granted = await broker.acquire(user, connection)
        except BrokerDownError:
            broker = self._fallback
            granted = await broker.acquire(user, connection)
        if not granted:
            raise ProblemError(ErrorCode.STREAM_TOO_MANY, headers={"Retry-After": "30"})
        return broker

    async def _renew(self, broker: SseBroker, user: str, connection: str) -> None:
        """همان پخش‌کننده‌ای که جا داد تمدید می‌کند؛ وگرنه جایی گرفته می‌شد که هیچ‌کس پسش نمی‌دهد."""
        while True:
            await asyncio.sleep(CONNECTION_TTL_S / 3)
            with contextlib.suppress(BrokerDownError):
                await broker.acquire(user, connection)

    async def _backlog(self, tenant_id: UUID, last_event_id: str) -> list[SseMessage] | None:
        after = EventId.parse(last_event_id)
        if after is None:
            return None
        try:
            return await self._broker.replay(tenant_id, after)
        except BrokerDownError:
            return None


class SseResponse(Response):
    """پاسخ جریانی. اتصال هنگام فرستادن پاسخ گرفته می‌شود، پس ردش هنوز problem+json است و هیچ مسیر خطایی جا نشت
    نمی‌دهد.

    قطع کلاینت همان لحظه شناخته می‌شود، نه در heartbeat بعدی؛ وگرنه سه بار تازه کردن صفحه سقف اتصال را پر می‌کرد.
    """

    media_type = "text/event-stream"

    def __init__(
        self,
        hub: SseHub,
        *,
        tenant_id: UUID,
        user_id: UUID,
        topics: Collection[str],
        last_event_id: str | None = None,
        heartbeat_s: float = HEARTBEAT_S,
        lifetime_s: float = LIFETIME_S,
        stall_s: float = STALL_S,
    ) -> None:
        super().__init__(
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"}, media_type=f"{self.media_type}"
        )
        del self.headers["content-length"]
        self._hub = hub
        self._tenant_id = tenant_id
        self._user_id = user_id
        self._topics = frozenset(topics)
        self._last_event_id = last_event_id
        self._heartbeat_s = heartbeat_s
        self._lifetime_s = lifetime_s
        self._stall_s = stall_s

    @override
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def deliver(message: Message) -> None:
            """بافر پر کلاینتی که نمی‌خواند `send` را برای همیشه نگه می‌دارد."""
            try:
                async with asyncio.timeout(self._stall_s):
                    await send(message)
            except TimeoutError:
                raise _ClientStalledError from None

        async with self._hub.subscribe(
            self._tenant_id, self._user_id, self._topics, last_event_id=self._last_event_id
        ) as subscription:
            try:
                await self._stream(subscription, receive, deliver)
            except _ClientStalledError:
                log.info("sse_client_stalled", after_s=self._stall_s)  # پاسخ ناتمام می‌ماند و سرور اتصال را می‌بندد

    async def _stream(self, subscription: Subscription, receive: Receive, send: Send) -> None:
        await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
        writer = asyncio.create_task(self._write(subscription, send))
        gone = asyncio.create_task(_disconnected(receive))
        try:
            await asyncio.wait({writer, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (writer, gone):
                task.cancel()
            await asyncio.gather(writer, gone, return_exceptions=True)
        if not gone.cancelled() and gone.exception() is None:
            return
        if not writer.cancelled():
            writer.result()  # خطای فرستادن گم نشود
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    async def _write(self, subscription: Subscription, send: Send) -> None:
        async def body(chunk: bytes) -> None:
            await send({"type": "http.response.body", "body": chunk, "more_body": True})

        ready = canonical_json({"topics": sorted(self._topics)})
        await body(f"retry: {_RETRY_MS}\nevent: ready\ndata: {ready}\n\n".encode())
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(self._lifetime_s):
                while True:
                    try:
                        async with asyncio.timeout(self._heartbeat_s):
                            chunk = await subscription.queue.get()
                    except TimeoutError:
                        chunk = _PING
                    if chunk is None:
                        return
                    await body(chunk)


class _ClientStalledError(Exception):
    """کلاینت `stall_s` ثانیه هیچ نخواند."""


async def _disconnected(receive: Receive) -> None:
    while (await receive())["type"] != "http.disconnect":
        pass


_hub = SseHub()


def configure_sse_hub(hub: SseHub) -> SseHub:
    """مرکز اعلان همین فرایند را می‌گذارد و مقدار پیشین را برمی‌گرداند. پیش‌فرض، پخش درون‌فرایندی است."""
    global _hub
    previous, _hub = _hub, hub
    return previous


def current_sse_hub() -> SseHub:
    return _hub
