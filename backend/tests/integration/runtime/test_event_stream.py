"""`GET /api/v1/events/stream` روی خود برنامه: موضوع، مجوز، بازپخش، سقف اتصال و جدایی مستأجر (۰۱ §۵-۱۰، D-33)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.sse import Stream, open_stream
from tests.support.tenants import SeedTenant, add_member, ctx_for

from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.sse import SseEvent, SseTopic, current_sse_hub
from hesabketab.kernel.sse.model import TOPICS

pytestmark = pytest.mark.db
URL = "/api/v1/events/stream"
Allow = Callable[..., Any]


@pytest.fixture
async def edge(app_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[EdgeUnderTest]:
    monkeypatch.setitem(TOPICS, "test.notice", SseTopic("test.notice", None))
    async with serving(app_settings) as served:
        yield served


@pytest.fixture
async def api(edge: EdgeUnderTest, tenant_a: SeedTenant, allow_permissions: Allow) -> httpx.AsyncClient:
    allow_permissions({"core.job.read"})
    return await edge.client(tenant_a.owner)


async def ready(stream: Stream) -> list[str]:
    first = await stream.next()
    assert first is not None, stream.body
    assert (first["event"], first["retry"]) == ("ready", "3000")
    return list(first["data"]["topics"])


async def test_a_change_reaches_the_open_stream(
    edge: EdgeUnderTest, api: httpx.AsyncClient, tenant_a: SeedTenant
) -> None:
    async with open_stream(edge.app, api, f"{URL}?topics=jobs,test.notice") as stream:
        assert (stream.status, stream.headers["content-type"]) == (200, "text/event-stream; charset=utf-8")
        assert (stream.headers["cache-control"], stream.headers["x-accel-buffering"]) == ("no-store", "no")
        assert await ready(stream) == ["jobs", "test.notice"]
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            event = SseEvent("order-7", version=4)
            uow.run_after_commit(lambda: current_sse_hub().publish(tenant_a.id, "test.notice", event))
            assert await stream.silent()  # پیش از COMMIT هیچ
        message = await stream.next()
        assert message is not None
        assert message["data"] == {"topic": "test.notice", "key": "order-7", "version": 4}


async def test_streams_are_separated_by_tenant_user_and_topic(
    edge: EdgeUnderTest,
    api: httpx.AsyncClient,
    db: Database,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
) -> None:
    hub, other = current_sse_hub(), add_member(db, tenant_a, "همکار")
    async with open_stream(edge.app, api, f"{URL}?topics=jobs") as stream:
        await ready(stream)
        await hub.publish(tenant_b.id, "jobs", SseEvent("foreign"))
        await hub.publish(tenant_a.id, "test.notice", SseEvent("unsubscribed"))
        await hub.publish(tenant_a.id, "jobs", SseEvent("colleague", user_id=other.user_id))
        assert await stream.silent()
        await hub.publish(tenant_a.id, "jobs", SseEvent("mine", user_id=tenant_a.owner.user_id))
        message = await stream.next()
        assert message is not None
        assert message["data"]["key"] == "mine"


async def test_a_reconnect_replays_what_was_missed(
    edge: EdgeUnderTest, api: httpx.AsyncClient, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    hub = current_sse_hub()
    async with open_stream(edge.app, api, f"{URL}?topics=jobs") as stream:
        await ready(stream)
        await hub.publish(tenant_a.id, "jobs", SseEvent("one"))
        message = await stream.next()
        assert message is not None
        last = message["id"]
    for tenant, key in ((tenant_a, "two"), (tenant_b, "foreign"), (tenant_a, "three")):
        await hub.publish(tenant.id, "jobs", SseEvent(key))
    async with open_stream(edge.app, api, f"{URL}?topics=jobs", last_event_id=last) as stream:
        await ready(stream)
        missed = [await stream.next(), await stream.next()]
        assert [m["data"]["key"] for m in missed if m] == ["two", "three"]
        assert await stream.silent()
    for unknown in ("1-1", "not-an-id"):  # کهنه‌تر از بافر، یا از سروری دیگر
        async with open_stream(edge.app, api, f"{URL}?topics=jobs", last_event_id=unknown) as stream:
            await ready(stream)
            message = await stream.next()
            assert message is not None
            assert message["event"] == "resync"


async def test_the_fourth_stream_of_a_user_waits(
    edge: EdgeUnderTest, api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant
) -> None:
    url = f"{URL}?topics=jobs"
    async with open_stream(edge.app, api, url) as first, open_stream(edge.app, api, url):
        async with open_stream(edge.app, api, url) as third:
            assert third.status == 200
            response = await api.get(url)
            assert (response.status_code, response.json()["code"]) == (429, "core.stream.too_many")
            assert response.headers["retry-after"] == "30"
            colleague = await edge.client(add_member(db, tenant_a, "همکار"))
            async with open_stream(edge.app, colleague, url) as theirs:
                assert theirs.status == 200
        async with open_stream(edge.app, api, url) as again:  # قطع کلاینت همان لحظه جا را آزاد کرد
            assert again.status == 200
        assert await ready(first) == ["jobs"]


@pytest.mark.parametrize("topics", ["", ",", "jobs,missing", ",".join(f"t{i}" for i in range(21))])
async def test_unknown_topics_are_refused(api: httpx.AsyncClient, topics: str) -> None:
    response = await api.get(URL, params={"topics": topics})
    assert response.status_code == 422
    assert [(e["pointer"], e["code"]) for e in response.json()["errors"]] == [
        ("/query/topics", "core.stream.topic_unknown")
    ]


async def test_only_permitted_topics_are_opened(
    edge: EdgeUnderTest, tenant_a: SeedTenant, allow_permissions: Allow
) -> None:
    allow_permissions(set())
    api = await edge.client(tenant_a.owner)
    async with open_stream(edge.app, api, f"{URL}?topics=jobs,test.notice") as stream:
        assert await ready(stream) == ["test.notice"]
        await current_sse_hub().publish(tenant_a.id, "jobs", SseEvent("hidden"))
        assert await stream.silent()
    refused = await api.get(f"{URL}?topics=jobs")
    assert (refused.status_code, refused.json()["code"]) == (403, "core.auth.forbidden")
    anonymous = await (await edge.anonymous(tenant_a.ref)).get(f"{URL}?topics=test.notice")
    assert anonymous.status_code == 401


async def test_closing_the_process_ends_every_stream(edge: EdgeUnderTest, api: httpx.AsyncClient) -> None:
    async with open_stream(edge.app, api, f"{URL}?topics=jobs") as stream:
        await ready(stream)
        current_sse_hub().close()
        assert await stream.next() is None
        refused = await api.get(f"{URL}?topics=jobs")
        assert (refused.status_code, refused.headers["retry-after"]) == (503, "2")


async def test_the_connection_of_the_database_is_free_while_streaming(
    edge: EdgeUnderTest, api: httpx.AsyncClient, db: Database
) -> None:
    """جریان پنج‌دقیقه‌ای تراکنش یا اتصال استخر را نگه نمی‌دارد."""
    async with open_stream(edge.app, api, f"{URL}?topics=jobs") as stream:
        await ready(stream)
        with db.admin() as conn:
            states = conn.execute(
                "SELECT state FROM pg_stat_activity WHERE datname = current_database()"
                " AND usename = 'hk_app' AND backend_type = 'client backend'"  # autovacuum هم این‌جا «active» است
            ).fetchall()
        assert {state for (state,) in states} == {"idle"}  # استخر اتصال دارد و هیچ‌کدام مشغول نیست
