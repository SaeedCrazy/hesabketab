"""پخش پیام میان دو فرایند با سرور واقعی Valkey: بازپخش، سقف اتصال و قطع و وصل سرور (۰۱ §۵-۱۰)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
import valkey
from structlog.testing import capture_logs
from tests.support.valkey_server import ENV, ValkeyServer, local_server, server_binary, valkey_url

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.sse import SseEvent
from hesabketab.kernel.sse import broker as broker_module
from hesabketab.kernel.sse.broker import MAX_CONNECTIONS, BrokerDownError, ValkeyBroker
from hesabketab.kernel.sse.hub import SseHub, Subscription
from hesabketab.kernel.sse.model import EventId

TOPICS = ["jobs"]


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with valkey_url() as found:
        if found is None:
            pytest.skip(f"no valkey-server or redis-server on this machine and {ENV} is not set")
        yield found


@pytest.fixture
def server() -> Iterator[ValkeyServer]:
    if server_binary() is None:
        pytest.skip("this test stops and starts its own server; none is installed")
    with local_server() as running:
        yield running


@asynccontextmanager
async def hub_on(url: str) -> AsyncIterator[SseHub]:
    """یک فرایند API؛ وقتی برمی‌گردد که واقعاً مشترک کانال شده باشد."""
    hub = SseHub(ValkeyBroker(url))
    ready = asyncio.Event()
    original = hub.resync

    def resync() -> None:
        original()
        ready.set()

    hub.resync = resync  # type: ignore[method-assign]
    async with hub.running():
        await asyncio.wait_for(ready.wait(), 10)
        yield hub


async def take(subscription: Subscription) -> str:
    chunk = await asyncio.wait_for(subscription.queue.get(), 5)
    assert chunk is not None
    return chunk.decode()


async def test_a_worker_reaches_the_streams_of_every_api_process(url: str) -> None:
    tenant, user = uuid4(), uuid4()
    worker = SseHub(ValkeyBroker(url))  # کارگر فقط منتشر می‌کند
    async with (
        hub_on(url) as one,
        hub_on(url) as two,
        one.subscribe(tenant, user, TOPICS) as first,
        two.subscribe(tenant, uuid4(), TOPICS) as second,
    ):
        await worker.publish(uuid4(), "jobs", SseEvent("foreign"))
        await worker.publish(tenant, "jobs", SseEvent("shared", version=3))
        await worker.publish(tenant, "jobs", SseEvent("private", user_id=user))
        await worker.publish(tenant, "jobs", SseEvent("last"))
        seen = [await take(first) for _ in range(3)]
        assert ['"key":"shared"' in seen[0], '"key":"private"' in seen[1], '"key":"last"' in seen[2]] == [True] * 3
        assert '"version":3' in seen[0]
        assert ["shared" in await take(second), "last" in await take(second)] == [True, True]
    await worker.aclose()


async def test_a_reconnect_to_another_process_replays(url: str) -> None:
    tenant, user = uuid4(), uuid4()
    async with hub_on(url) as one, hub_on(url) as two:
        async with one.subscribe(tenant, user, TOPICS) as stream:
            await one.publish(tenant, "jobs", SseEvent("a"))
            last = (await take(stream)).split("\n")[0].removeprefix("id: ")
        await one.publish(tenant, "jobs", SseEvent("b"))
        await one.publish(tenant, "other", SseEvent("not asked"))
        await one.publish(tenant, "jobs", SseEvent("c"))
        async with two.subscribe(tenant, user, TOPICS, last_event_id=last) as stream:
            assert ['"key":"b"' in await take(stream), '"key":"c"' in await take(stream)] == [True, True]
            assert stream.queue.empty()
        async with two.subscribe(uuid4(), user, TOPICS, last_event_id=last) as stream:
            assert "event: resync" in await take(stream)  # بافری برای این مستأجر نیست


async def test_replay_knows_what_fell_out_of_the_buffer(url: str) -> None:
    broker, tenant = ValkeyBroker(url), uuid4()
    await broker.publish(tenant, "jobs", SseEvent("a"))
    await broker.publish(tenant, "jobs", SseEvent("b", version=2, user_id=uuid4()))
    client = valkey.Valkey.from_url(url, decode_responses=True)
    stream = f"hk:sse:{tenant}"
    entries = client.xrange(stream)
    ids = [EventId.parse(entry) for entry, _ in entries]  # type: ignore[union-attr]
    assert ids[0] is not None
    replayed = await broker.replay(tenant, ids[0])
    assert replayed is not None
    assert [(m.event.key, m.event.version, m.event.user_id is None) for m in replayed] == [("b", 2, False)]
    assert await broker.replay(tenant, EventId(ids[0].ms - 1, 0)) is None  # پیش از نخستین پیام بافر
    newest = ids[1]
    assert newest is not None
    assert await broker.replay(tenant, newest) == []
    for foreign in (EventId(newest.ms, newest.seq + 1), EventId(newest.ms + 3_600_000, 0)):
        assert await broker.replay(tenant, foreign) is None  # از سروری با ساعت جلوتر؛ این‌جا هرگز داده نشده است
    assert 0 < int(str(client.ttl(stream))) <= broker_module.BUFFER_S
    client.xadd(stream, {"m": "not json"})
    replayed = await broker.replay(tenant, ids[0])
    assert replayed is not None
    assert len(replayed) == 1  # پیام ناخوانا بقیه را نمی‌اندازد
    client.close()  # type: ignore[no-untyped-call]
    await broker.aclose()


async def test_connections_are_counted_across_processes(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    tenant, user = uuid4(), uuid4()
    async with (
        hub_on(url) as one,
        hub_on(url) as two,
        one.subscribe(tenant, user, TOPICS),
        two.subscribe(tenant, user, TOPICS),
    ):
        async with one.subscribe(tenant, user, TOPICS):
            with pytest.raises(ProblemError) as refused:
                async with two.subscribe(tenant, user, TOPICS):
                    pass
            assert refused.value.code is ErrorCode.STREAM_TOO_MANY
        async with two.subscribe(tenant, user, TOPICS):
            pass
    # فرایندی که کشته شد جای اتصال‌هایش را پس نمی‌دهد؛ زمان این کار را می‌کند
    monkeypatch.setattr(broker_module, "CONNECTION_TTL_S", 1)
    broker = ValkeyBroker(url)
    who = f"{tenant}:{uuid4()}"
    assert [await broker.acquire(who, str(i)) for i in range(MAX_CONNECTIONS + 1)] == [True] * MAX_CONNECTIONS + [False]
    assert await broker.acquire(who, "0") is True  # تمدید
    await asyncio.sleep(2.1)
    assert await broker.acquire(who, "new") is True
    await broker.aclose()


async def test_the_stream_survives_a_restart_of_the_server(
    server: ValkeyServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broker_module, "_RECONNECT_S", (0.05, 0.2))
    tenant, user = uuid4(), uuid4()
    with capture_logs() as logs:
        async with hub_on(server.url) as hub, hub.subscribe(tenant, user, TOPICS) as stream:
            server.stop()
            await hub.publish(tenant, "jobs", SseEvent("local"))
            assert '"key":"local"' in await take(stream)  # پخش درون همین فرایند ادامه دارد
            async with hub.subscribe(tenant, user, TOPICS, last_event_id="1-1") as degraded:
                assert "event: resync" in await take(degraded)
            with pytest.raises(BrokerDownError):
                await ValkeyBroker(server.url).acquire("u", "c")
            await asyncio.sleep(0.3)
            server.start()
            while "event: resync" not in await take(stream):
                pass
            await hub.publish(tenant, "jobs", SseEvent("back"))
            assert '"key":"back"' in await take(stream)
    assert {"sse_publish_degraded", "sse_listener_lost"} <= {entry["event"] for entry in logs}


async def test_a_quiet_channel_is_not_a_lost_connection(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(broker_module, "_SILENCE_S", 1.0)
    tenant = uuid4()
    with capture_logs() as logs:
        async with hub_on(url) as hub, hub.subscribe(tenant, uuid4(), TOPICS) as stream:
            await asyncio.sleep(5.5)  # بیش از سقف خواندن پیش‌فرض کتابخانه و چند PING
            assert stream.queue.empty()  # نه resync ناخواسته، نه پاسخ PING
            await hub.publish(tenant, "jobs", SseEvent("after silence"))
            assert '"key":"after silence"' in await take(stream)
    assert [entry["event"] for entry in logs] == []


async def test_a_server_that_stops_answering_is_noticed(server: ValkeyServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(broker_module, "_SILENCE_S", 0.3)
    monkeypatch.setattr(broker_module, "_RECONNECT_S", (0.05, 0.2))
    tenant = uuid4()
    with capture_logs() as logs:
        async with hub_on(server.url) as hub, hub.subscribe(tenant, uuid4(), TOPICS) as stream:
            server.freeze()
            async with asyncio.timeout(10):
                while not any(entry["event"] == "sse_listener_lost" for entry in logs):  # noqa: ASYNC110
                    await asyncio.sleep(0.05)
            server.thaw()
            assert "event: resync" in await take(stream)
            await hub.publish(tenant, "jobs", SseEvent("back"))
            assert '"key":"back"' in await take(stream)
