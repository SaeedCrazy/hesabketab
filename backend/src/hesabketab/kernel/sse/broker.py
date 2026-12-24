"""پخش پیام میان فرایندها، بافر پنج‌دقیقه‌ای و شمار اتصال هر کاربر.

`LocalBroker` درون همین فرایند است (On-prem بی Valkey، آزمون). `ValkeyBroker` میان همهٔ فرایندهای سلول است. هیچ‌کدام
تضمین تحویل ندارند؛ اثر پایدار همیشه از outbox می‌رود و کلاینت هر ۳۰ ثانیه هم خودش می‌پرسد.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections import OrderedDict, deque
from collections.abc import AsyncIterator, Callable
from typing import Any, Protocol, cast
from uuid import UUID

import structlog
import valkey.asyncio as valkey
from valkey.exceptions import ValkeyError

from hesabketab.kernel.sse.model import EventId, SseEvent, SseMessage

__all__ = [
    "BUFFER_S",
    "CONNECTION_TTL_S",
    "MAX_CONNECTIONS",
    "BrokerDownError",
    "LocalBroker",
    "SseBroker",
    "ValkeyBroker",
]

BUFFER_S = 300
MAX_CONNECTIONS = 3
_MAX_MESSAGES = 1000  # هر مستأجر
_MAX_TENANTS = 1000
CONNECTION_TTL_S = 60  # اتصالی که این مدت تمدید نشود دیگر شمرده نمی‌شود (فرایند مرده)
log = structlog.get_logger("hesabketab.sse")

type Deliver = Callable[[SseMessage], None]
type Resync = Callable[[], None]


class BrokerDownError(Exception):
    """پخش‌کنندهٔ مشترک در دسترس نیست."""


class SseBroker(Protocol):
    async def publish(self, tenant_id: UUID, topic: str, event: SseEvent) -> None: ...

    async def replay(self, tenant_id: UUID, after: EventId) -> list[SseMessage] | None:
        """پیام‌های پس از `after`، فقط اگر خود `after` هنوز در بافر باشد. وگرنه None: شاید چیزی از بافر افتاده باشد، یا
        شناسه از بافر دیگری (ساعتی جلوتر، فرایندی دیگر) است و «پس از آن» معنایی ندارد.
        """
        ...

    async def acquire(self, user: str, connection: str) -> bool:
        """جای یک اتصال (یا تمدید همان)؛ False یعنی کاربر به سقف رسیده است."""
        ...

    async def release(self, user: str, connection: str) -> None: ...

    async def run(self, deliver: Deliver, resync: Resync) -> None:
        """تا لغو، پیام‌ها را به `deliver` می‌دهد."""
        ...

    async def aclose(self) -> None: ...


class LocalBroker:
    def __init__(self, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._last = EventId(0, 0)
        self._buffers: OrderedDict[UUID, deque[SseMessage]] = OrderedDict()
        self._connections: dict[str, dict[str, float]] = {}
        self._deliver: Deliver = lambda _: None

    def _next_id(self) -> EventId:
        """همیشه جلو می‌رود، حتی اگر ساعت سرور عقب کشیده شود."""
        now = int(self._clock() * 1000)
        self._last = EventId(now, 0) if now > self._last.ms else EventId(self._last.ms, self._last.seq + 1)
        return self._last

    async def publish(self, tenant_id: UUID, topic: str, event: SseEvent) -> None:
        message = SseMessage(self._next_id(), tenant_id, topic, event)
        buffer = self._buffers.setdefault(tenant_id, deque(maxlen=_MAX_MESSAGES))
        buffer.append(message)
        self._buffers.move_to_end(tenant_id)
        while len(self._buffers) > _MAX_TENANTS:
            self._buffers.popitem(last=False)
        self._deliver(message)

    async def replay(self, tenant_id: UUID, after: EventId) -> list[SseMessage] | None:
        buffer = self._buffers.get(tenant_id)
        if not buffer or after.ms < self._last.ms - BUFFER_S * 1000 or all(m.id != after for m in buffer):
            return None
        return [m for m in buffer if m.id > after]

    async def acquire(self, user: str, connection: str) -> bool:
        held = self._connections.setdefault(user, {})
        now = self._clock()
        for stale in [c for c, seen in held.items() if seen < now - CONNECTION_TTL_S]:
            del held[stale]
        if connection not in held and len(held) >= MAX_CONNECTIONS:
            return False
        held[connection] = now
        return True

    async def release(self, user: str, connection: str) -> None:
        held = self._connections.get(user, {})
        held.pop(connection, None)
        if not held:
            self._connections.pop(user, None)

    async def run(self, deliver: Deliver, resync: Resync) -> None:
        self._deliver = deliver
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        self._deliver = lambda _: None


_CHANNEL = "hk:sse"
_TIMEOUT_S = 2.0
_RECONNECT_S = (1.0, 15.0)
_SILENCE_S = 30.0
_VALKEY_DOWN = (ValkeyError, OSError, TimeoutError)
# یک اسکریپت تا ترتیب شناسه‌ها و ترتیب پخش یکی باشد
_PUBLISH = """
local id = redis.call('XADD', KEYS[1], 'MAXLEN', '~', ARGV[1], '*', 'm', ARGV[3])
redis.call('EXPIRE', KEYS[1], ARGV[2])
redis.call('PUBLISH', KEYS[2], id .. ' ' .. ARGV[3])
return id
"""
_ACQUIRE = """
local t = redis.call('TIME')
local now = tonumber(t[1])
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - tonumber(ARGV[2]))
if not redis.call('ZSCORE', KEYS[1], ARGV[1]) and redis.call('ZCARD', KEYS[1]) >= tonumber(ARGV[3]) then
  return 0
end
redis.call('ZADD', KEYS[1], now, ARGV[1])
redis.call('EXPIRE', KEYS[1], ARGV[2])
return 1
"""


class ValkeyBroker:
    def __init__(self, url: str) -> None:
        self._client = valkey.Valkey.from_url(
            url, protocol=3, decode_responses=True, socket_timeout=_TIMEOUT_S, socket_connect_timeout=_TIMEOUT_S
        )
        self._publish = self._client.register_script(_PUBLISH)
        self._acquire = self._client.register_script(_ACQUIRE)
        # RESP2: پاسخ PING روی اتصال مشترک کانال پیامی از نوع `pong` است، نه متنی میان پیام‌ها
        self._listener = valkey.Valkey.from_url(
            url, protocol=2, decode_responses=True, socket_timeout=_TIMEOUT_S, socket_connect_timeout=_TIMEOUT_S
        )

    @staticmethod
    def _stream(tenant_id: UUID) -> str:
        return f"hk:sse:{tenant_id}"

    async def publish(self, tenant_id: UUID, topic: str, event: SseEvent) -> None:
        body = json.dumps(
            [str(tenant_id), topic, event.key, event.version, str(event.user_id) if event.user_id else None]
        )
        try:
            await self._publish(keys=[self._stream(tenant_id), _CHANNEL], args=[_MAX_MESSAGES, BUFFER_S, body])
        except _VALKEY_DOWN as exc:
            raise BrokerDownError(type(exc).__name__) from exc

    async def replay(self, tenant_id: UUID, after: EventId) -> list[SseMessage] | None:
        stream = self._stream(tenant_id)
        try:
            async with self._client.pipeline(transaction=True) as pipe:
                pipe.time()
                pipe.xrange(stream, min=str(after))
                (seconds, _), found = await pipe.execute()
        except _VALKEY_DOWN as exc:
            raise BrokerDownError(type(exc).__name__) from exc
        if not found or found[0][0] != str(after) or after.ms < (int(seconds) - BUFFER_S) * 1000:
            return None
        return [m for entry, fields in found[1:] if (m := _decode(entry, fields["m"])) is not None]

    async def acquire(self, user: str, connection: str) -> bool:
        try:
            reply = await self._acquire(keys=[f"hk:sse:c:{user}"], args=[connection, CONNECTION_TTL_S, MAX_CONNECTIONS])
        except _VALKEY_DOWN as exc:
            raise BrokerDownError(type(exc).__name__) from exc
        return int(cast("Any", reply)) == 1

    async def release(self, user: str, connection: str) -> None:
        with contextlib.suppress(*_VALKEY_DOWN):  # پس از CONNECTION_TTL_S خودش آزاد می‌شود
            await self._client.zrem(f"hk:sse:c:{user}", connection)

    async def run(self, deliver: Deliver, resync: Resync) -> None:
        pause = _RECONNECT_S[0]
        try:
            while True:
                try:
                    async with self._listener.pubsub() as channel:
                        await channel.subscribe(_CHANNEL)
                        resync()  # شاید پیش از وصل شدن پیامی رفته باشد
                        pause = _RECONNECT_S[0]
                        async for data in _published(channel):
                            entry, _, body = data.partition(" ")
                            if (message := _decode(entry, body)) is not None:
                                deliver(message)
                except _VALKEY_DOWN as exc:
                    log.warning("sse_listener_lost", error=type(exc).__name__, retry_in_s=pause)
                    await asyncio.sleep(pause)
                    pause = min(pause * 2, _RECONNECT_S[1])
        finally:
            await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()
        await self._listener.aclose()


async def _published(channel: Any) -> AsyncIterator[str]:
    """پیام‌های کانال. سکوت خطا نیست: پس از `_SILENCE_S` یک PING می‌رود و فقط بی‌جواب ماندن آن یعنی اتصال مرده است.

    سقف پیش‌فرض خود کتابخانه (۵ ثانیه) کانال آرام را قطع‌شده می‌دید و هر چند ثانیه همهٔ کلاینت‌ها را به خواندن دوباره
    وامی‌داشت.
    """
    asked = False
    while True:
        raw = await channel.get_message(timeout=_SILENCE_S)
        if raw is not None:
            asked = False
            if raw["type"] == "message":
                yield str(raw["data"])
        elif asked:
            raise TimeoutError
        else:
            asked = True
            await channel.ping()


def _decode(entry: str, body: str) -> SseMessage | None:
    identifier = EventId.parse(entry)
    try:
        tenant_id, topic, key, version, user_id = json.loads(body)
        event = SseEvent(str(key), version, UUID(user_id) if user_id else None)
        return SseMessage(identifier, UUID(tenant_id), str(topic), event) if identifier else None
    except (ValueError, TypeError):
        log.warning("sse_message_unreadable")
        return None
