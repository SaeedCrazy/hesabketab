"""اعلان بی‌درنگ درون یک فرایند: ترتیب، بازپخش، کلاینت کند، سقف اتصال و خاموشی (D-33)."""

from __future__ import annotations

import asyncio
import signal
from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from typing import Any, override
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from starlette.types import Message
from structlog.testing import capture_logs
from tests.support.runtime_fakes import soon

from hesabketab.kernel.http.errors import ProblemError
from hesabketab.kernel.settings import SecretRef, Settings
from hesabketab.kernel.sse import (
    LocalBroker,
    SseEvent,
    SseHub,
    SseResponse,
    SseTopic,
    ValkeyBroker,
    current_sse_hub,
    register_topic,
    sse_hub_of,
    sse_lifespan,
)
from hesabketab.kernel.sse import hub as hub_module
from hesabketab.kernel.sse.broker import BUFFER_S, CONNECTION_TTL_S, BrokerDownError
from hesabketab.kernel.sse.hub import Subscription, configure_sse_hub
from hesabketab.kernel.sse.model import TOPICS, EventId, SseMessage

TENANT, USER = uuid4(), uuid4()


class Down(LocalBroker):
    """پخش‌کنندهٔ مشترک که هر وقت بخواهیم قطع می‌شود."""

    down = True
    renewed = 0

    def _check(self) -> None:
        if self.down:
            raise BrokerDownError("ConnectionError")

    @override
    async def publish(self, tenant_id: UUID, topic: str, event: SseEvent) -> None:
        self._check()
        await super().publish(tenant_id, topic, event)

    @override
    async def replay(self, tenant_id: UUID, after: EventId) -> list[SseMessage] | None:
        self._check()
        return await super().replay(tenant_id, after)

    @override
    async def acquire(self, user: str, connection: str) -> bool:
        self.renewed += 1
        self._check()
        return await super().acquire(user, connection)


def drain(subscription: Subscription) -> list[bytes | None]:
    return [subscription.queue.get_nowait() for _ in range(subscription.queue.qsize())]


def keys(chunks: Collection[bytes | None]) -> list[str]:
    return [c.decode().split('"key":"')[1].split('"')[0] if c and b'"key"' in c else repr(c) for c in chunks]


# ---------------------------------------------------------------- مدل و موضوع


def test_a_message_names_the_change_and_never_carries_data() -> None:
    message = SseMessage(EventId(5, 1), TENANT, "jobs", SseEvent("k", 3, USER))
    text = message.encode().decode()
    assert text.startswith("id: 5-1\n")
    assert text.endswith("\n\n")
    assert '"key":"k"' in text
    assert '"version":3' in text
    assert str(TENANT) not in text
    assert str(USER) not in text


def test_event_ids_are_ordered_numbers() -> None:
    assert EventId.parse("9-2") == EventId(9, 2) < EventId(10, 0)
    for bad in ("", "9", "9-", "a-1", "9-1 ", "9-1\n", "9" * 16 + "-1", "۹-۱x"):
        assert EventId.parse(bad) is None


def test_topics_are_registered_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hesabketab.kernel.sse.model.TOPICS", dict(TOPICS))
    topic = register_topic(SseTopic("sales.test", "sales.invoice.read"))
    assert register_topic(topic) is topic
    with pytest.raises(ValueError, match="twice"):
        register_topic(SseTopic("sales.test", None))
    with pytest.raises(ValueError, match="invalid"):
        register_topic(SseTopic("Sales Test", None))


# ---------------------------------------------------------------- پخش درون فرایند


async def test_ids_never_go_back_even_when_the_clock_does() -> None:
    now = [1000.0]
    broker, seen = LocalBroker(clock=lambda: now[0]), list[SseMessage]()
    running = asyncio.create_task(broker.run(seen.append, lambda: None))
    await asyncio.sleep(0)
    for moment in (1000.0, 1000.0, 400.0, 1001.0):
        now[0] = moment
        await broker.publish(TENANT, "jobs", SseEvent("k"))
    running.cancel()
    ids = [m.id for m in seen]
    assert ids == sorted(set(ids))
    assert ids[0] == EventId(1_000_000, 0)


async def test_replay_is_complete_or_refused() -> None:
    now = [1000.0]
    broker = LocalBroker(clock=lambda: now[0])
    assert await broker.replay(TENANT, EventId(1, 0)) is None  # بافری نیست: شاید فرایند تازه بالا آمده
    for i in range(3):
        now[0] += 1
        await broker.publish(TENANT, "jobs", SseEvent(str(i)))
    first = EventId(1_001_000, 0)
    assert [m.event.key for m in await broker.replay(TENANT, first) or []] == ["1", "2"]
    assert await broker.replay(TENANT, EventId(1_003_000, 0)) == []
    assert await broker.replay(TENANT, EventId(1_000_999, 0)) is None  # پیش از نخستین پیام بافر
    for foreign in (EventId(1_002_000, 5), EventId(1_003_000, 1), EventId(10**14, 0)):
        assert await broker.replay(TENANT, foreign) is None  # شناسه‌ای که این بافر هرگز نداده است
    now[0] += BUFFER_S + 1
    await broker.publish(uuid4(), "jobs", SseEvent("other"))
    assert await broker.replay(TENANT, first) is None  # کهنه‌تر از بافر


async def test_a_restart_with_an_earlier_clock_asks_for_a_resync() -> None:
    """فرایند تازه با ساعت یک ساعت عقب‌تر: شناسهٔ کلاینت از همهٔ پیام‌های تازه جلوتر است، ولی او آن‌ها را ندیده است."""
    before, after = LocalBroker(clock=lambda: 7200.0), LocalBroker(clock=lambda: 3600.0)
    seen: list[SseMessage] = []
    running = asyncio.create_task(before.run(seen.append, lambda: None))
    await asyncio.sleep(0)
    await before.publish(TENANT, "jobs", SseEvent("old"))
    running.cancel()
    for i in range(3):
        await after.publish(TENANT, "jobs", SseEvent(str(i)))
    assert await after.replay(TENANT, seen[0].id) is None


async def test_the_buffer_of_the_process_has_a_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hesabketab.kernel.sse.broker._MAX_TENANTS", 2)
    broker, tenants = LocalBroker(clock=lambda: 1.0), [uuid4() for _ in range(3)]
    for tenant in tenants:
        await broker.publish(tenant, "jobs", SseEvent("k"))
    found = [await broker.replay(t, EventId(1000, n)) is not None for n, t in enumerate(tenants)]
    assert found == [False, True, True]


async def test_three_connections_per_user() -> None:
    now = [0.0]
    broker = LocalBroker(clock=lambda: now[0])
    assert [await broker.acquire("u", str(i)) for i in range(4)] == [True, True, True, False]
    assert await broker.acquire("other", "x")
    assert await broker.acquire("u", "0")  # تمدید
    await broker.release("u", "1")
    assert await broker.acquire("u", "3")
    now[0] += CONNECTION_TTL_S + 1  # فرایندی که تمدید نمی‌کند مرده است
    assert await broker.acquire("u", "4")
    for connection in ("4", "4"):
        await broker.release("u", connection)


# ---------------------------------------------------------------- مرکز


@asynccontextmanager
async def running(broker: LocalBroker | None = None) -> AsyncIterator[SseHub]:
    hub = SseHub(broker)
    async with hub.running():
        yield hub


async def test_a_reconnect_loses_and_repeats_nothing() -> None:
    """پیامی که وسط خواندن بافر می‌رسد هم در بافر است و هم در صف؛ یک بار دیده می‌شود."""

    class Slow(LocalBroker):
        @override
        async def replay(self, tenant_id: UUID, after: EventId) -> list[SseMessage] | None:
            await self.publish(tenant_id, "jobs", SseEvent("during"))
            backlog = await super().replay(tenant_id, after)
            await self.publish(tenant_id, "jobs", SseEvent("after"))
            return backlog

    now = [1000.0]
    broker = Slow(clock=lambda: now[0])
    async with running(broker) as hub:
        for key in ("old", "missed"):
            await hub.publish(TENANT, "jobs", SseEvent(key))
        async with hub.subscribe(TENANT, USER, ["jobs"], last_event_id="1000000-0") as subscription:
            await hub.publish(TENANT, "jobs", SseEvent("live"))
            assert keys(drain(subscription)) == ["missed", "during", "after", "live"]
        async with hub.subscribe(TENANT, USER, ["jobs"], last_event_id="not-an-id") as subscription:
            assert b"event: resync" in (drain(subscription)[0] or b"")


async def test_who_sees_what() -> None:
    async with running() as hub, hub.subscribe(TENANT, USER, ["jobs", "sales"]) as mine:
        await hub.publish(uuid4(), "jobs", SseEvent("other tenant"))
        await hub.publish(TENANT, "stock", SseEvent("other topic"))
        await hub.publish(TENANT, "jobs", SseEvent("other user", user_id=uuid4()))
        await hub.publish(TENANT, "jobs", SseEvent("mine", user_id=USER))
        await hub.publish(TENANT, "sales", SseEvent("all"))
        assert keys(drain(mine)) == ["mine", "all"]


async def test_a_slow_client_is_closed_and_does_not_hold_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    async with (
        running() as hub,
        hub.subscribe(TENANT, USER, ["jobs"]) as slow,
        hub.subscribe(TENANT, USER, ["jobs"]) as fast,
    ):
        received = 0
        for i in range(500):
            await hub.publish(TENANT, "jobs", SseEvent(str(i)))
            received += len(drain(fast))
        chunks = drain(slow)
    assert received == 500
    assert (len(chunks), chunks[-1]) == (200, None)


async def test_without_the_shared_broker_the_process_serves_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_module, "CONNECTION_TTL_S", 0.06)
    broker = Down()
    async with running(broker) as hub:
        async with hub.subscribe(TENANT, USER, ["jobs"], last_event_id="1-0") as subscription:
            await hub.publish(TENANT, "jobs", SseEvent("local"))
            chunks = drain(subscription)
            assert b"event: resync" in (chunks[0] or b"")
            assert keys(chunks[1:]) == ["local"]
            broker.down = False
            asked = broker.renewed
            await asyncio.sleep(0.05)
            assert broker.renewed == asked  # جایی را که پخش‌کنندهٔ پشتیبان داد همان تمدید می‌کند
            await hub.publish(TENANT, "jobs", SseEvent("shared"))
            assert keys(drain(subscription)) == ["shared"]
        broker.down = True
        async with hub.subscribe(TENANT, USER, []), hub.subscribe(TENANT, USER, []), hub.subscribe(TENANT, USER, []):
            with pytest.raises(ProblemError) as error:
                async with hub.subscribe(TENANT, USER, []):
                    pytest.fail("the fourth connection was accepted")
    assert error.value.code.value == "core.stream.too_many"


async def test_a_closing_process_takes_no_new_stream() -> None:
    async with running() as hub, hub.subscribe(TENANT, USER, ["jobs"]) as subscription:
        hub.close()
        hub.close()
        assert drain(subscription)[0] is None
        with pytest.raises(ProblemError) as error:
            async with hub.subscribe(TENANT, USER, ["jobs"]):
                pytest.fail("accepted")
    assert error.value.code.value == "core.service.unavailable"


# ---------------------------------------------------------------- پاسخ


class Client:
    def __init__(self, hub: SseHub, **options: Any) -> None:
        self.sent: list[Message] = []
        self.started, self.gone = asyncio.Event(), asyncio.Event()
        response = SseResponse(hub, tenant_id=TENANT, user_id=USER, topics=["b", "a"], **options)
        self.task = asyncio.create_task(response({"type": "http"}, self._receive, self._send))

    async def _receive(self) -> Message:
        await self.gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: Message) -> None:
        self.sent.append(message)
        self.started.set()

    @property
    def body(self) -> bytes:
        return b"".join(m.get("body", b"") for m in self.sent)

    async def end(self) -> None:
        async with asyncio.timeout(3):
            await self.task


async def test_the_stream_starts_beats_and_ends() -> None:
    async with running() as hub:
        client = Client(hub, heartbeat_s=0.01, lifetime_s=0.2)
        await client.end()
    head = {k.decode(): v.decode() for k, v in client.sent[0]["headers"]}
    assert head["content-type"].startswith("text/event-stream")
    assert (head["cache-control"], head["x-accel-buffering"], "content-length" in head) == ("no-store", "no", False)
    assert client.body.startswith(b'retry: 3000\nevent: ready\ndata: {"topics":["a","b"]}\n\n')
    assert client.body.count(b": ping\n\n") >= 3
    assert client.sent[-1] == {"type": "http.response.body", "body": b"", "more_body": False}


async def test_a_client_that_leaves_frees_its_place_at_once() -> None:
    broker = LocalBroker()
    async with running(broker) as hub:
        for _ in range(8):  # تازه کردن پشت هم صفحه به سقف سه اتصال نمی‌خورد
            client = Client(hub)
            async with asyncio.timeout(3):
                await client.started.wait()
            client.gone.set()
            await client.end()
            assert client.sent[-1].get("more_body") is not False
        staying = Client(hub)
        await soon(lambda: len(staying.sent) == 2)
        hub.close()
        await staying.end()
        assert staying.sent[-1]["more_body"] is False


class Stalled(Client):
    """کلاینتی که پس از `reads` پیام دیگر هیچ نمی‌خواند: بافر سوکت پر است و `send` برنمی‌گردد."""

    def __init__(self, hub: SseHub, reads: int, **options: Any) -> None:
        self.reads = reads
        super().__init__(hub, stall_s=0.05, **options)

    @override
    async def _send(self, message: Message) -> None:
        if len(self.sent) >= self.reads:
            await asyncio.Event().wait()
        await super()._send(message)


@pytest.mark.parametrize("reads", [0, 1, 2, 3])
async def test_a_client_that_stops_reading_frees_its_place(reads: int) -> None:
    """سرآغاز، `ready`، پیام یا ضربان؛ هر کدام گیر کند اتصال در مهلت کوتاهی رها می‌شود، نه پس از پنج دقیقه."""
    async with running() as hub:
        client = Stalled(hub, reads, heartbeat_s=0.02)
        await soon(lambda: len(client.sent) == reads)
        await hub.publish(TENANT, "a", SseEvent("k"))
        with capture_logs() as logs:
            await client.end()
        assert [e["event"] for e in logs] == ["sse_client_stalled"]
        assert hub._all() == []


@pytest.mark.parametrize("ending", ["shutdown", "lifetime"])
async def test_the_last_chunk_has_a_deadline_too(ending: str) -> None:
    async with running() as hub:
        client = Stalled(hub, 2, lifetime_s=0.05 if ending == "lifetime" else 60)
        await soon(lambda: len(client.sent) == 2)
        if ending == "shutdown":
            hub.close()
        await client.end()
        assert hub._all() == []


async def test_a_failure_of_the_connection_is_not_hidden() -> None:
    class Broken(Client):
        @override
        async def _send(self, message: Message) -> None:
            if len(self.sent) == 1:
                raise RuntimeError("the server lost the connection")
            await super()._send(message)

    async with running() as hub:
        with pytest.raises(RuntimeError, match="lost the connection"):
            await Broken(hub).end()
        assert hub._all() == []


# ---------------------------------------------------------------- زندگی در فرایند


async def test_the_hub_follows_the_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("T_VALKEY", "redis://127.0.0.1:1/0")
    assert isinstance(sse_hub_of(Settings.model_construct(valkey_url=None))._broker, LocalBroker)
    hub = sse_hub_of(Settings.model_construct(valkey_url=SecretRef("env", "T_VALKEY")))
    assert isinstance(hub._broker, ValkeyBroker)
    await hub.aclose()


async def test_a_signal_closes_the_streams_before_the_server_waits() -> None:
    """سرور ASGI پیش از پایان lifespan منتظر اتصال‌های باز می‌ماند؛ پس خود سیگنال باید جریان را ببندد."""
    received: list[int] = []
    outside = current_sse_hub()
    before = {n: signal.signal(n, lambda number, _: received.append(number)) for n in (signal.SIGTERM, signal.SIGINT)}
    try:
        app = FastAPI()
        app.state.hk_settings = Settings.model_construct(valkey_url=None)
        async with sse_lifespan(app):
            hub = current_sse_hub()
            assert hub is not outside
            client = Client(hub)
            await soon(lambda: len(client.sent) == 2)
            signal.raise_signal(signal.SIGTERM)
            await client.end()
        assert received == [signal.SIGTERM]  # سرور هم سیگنال خودش را گرفت
        assert current_sse_hub() is outside
        signal.raise_signal(signal.SIGINT)
        assert received == [signal.SIGTERM, signal.SIGINT]  # گرداننده‌ها سر جای خود برگشتند
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


def test_the_hub_of_the_process_can_be_replaced() -> None:
    mine = SseHub()
    previous = configure_sse_hub(mine)
    assert current_sse_hub() is mine
    assert configure_sse_hub(previous) is mine
