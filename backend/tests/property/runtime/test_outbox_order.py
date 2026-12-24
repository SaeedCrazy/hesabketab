"""ترتیب رویدادهای هر aggregate با چند رلهٔ هم‌زمان و شکست‌های دلخواه (INV-OPS-02، INV-OBX-03)."""

from __future__ import annotations

from collections import defaultdict
from uuid import UUID

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from structlog.testing import capture_logs
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.runtime import publish, rows, subscribe
from tests.support.tenants import SeedTenant

from hesabketab.contracts.events import EventEnvelope
from hesabketab.core.infra.jobs import TenantReader
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.events import DeliveryStore, Relay, SubscriberRegistry
from hesabketab.kernel.events.relay import run_relay_once
from hesabketab.kernel.ids import uuid7

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-OPS-02")]
EVENT = "core.support_ticket.opened"
MAX_ATTEMPTS = 3
# هر رویداد: شمارهٔ aggregate و شمار شکست پیش از پیروزی؛ MAX_ATTEMPTS شکست یعنی هرگز نمی‌رسد
EVENTS = st.lists(st.tuples(st.integers(0, 2), st.sampled_from([0, 0, 0, 1, 2, MAX_ATTEMPTS])), min_size=1, max_size=9)


@pytest.fixture
def subscribers(db: Database) -> None:
    subscribe(db, "t.ordered", EVENT, ordered=True, max_attempts=MAX_ATTEMPTS)
    subscribe(db, "t.free", EVENT, ordered=False, max_attempts=MAX_ATTEMPTS)


class Consumer:
    """پس از COMMIT هر تحویل نام رویداد را نگه می‌دارد؛ پس ترتیب همان ترتیب اثرهای ثبت‌شده است."""

    def __init__(self, failures_left: dict[str, int]) -> None:
        self.left = dict(failures_left)
        self.committed: list[tuple[UUID, str]] = []

    async def handle(self, uow: UnitOfWork, event: EventEnvelope) -> None:
        text = str(event.payload["text"])
        if self.left[text] > 0:
            self.left[text] -= 1
            raise RuntimeError("not yet")

        async def note() -> None:
            self.committed.append((event.aggregate_id, text))

        uow.run_after_commit(note)


async def run_to_the_end(db: Database, router: DbRouter, consumers: dict[str, Consumer], relays: int) -> None:
    registry = SubscriberRegistry({name: {EVENT: consumer.handle} for name, consumer in consumers.items()})
    group = [
        Relay(DeliveryStore(router.dispatcher, worker=f"r{i}"), registry, TenantReader(), cell_id=router.cell_id)
        for i in range(relays)
    ]
    with psycopg.connect(db.admin_dsn, autocommit=True) as conn:
        for _ in range(200):
            runs = await race(relays, lambda i: run_relay_once(group[i], limit=5))
            assert failures(runs) == []
            waiting = conn.execute(  # backoff تمام شد
                "UPDATE core.outbox_delivery SET next_attempt_at = now()"
                " WHERE subscriber LIKE 't.%' AND status = 'pending' AND next_attempt_at > now()"
            ).rowcount
            if not waiting and not any(runs):
                return
    pytest.fail("the relays never became idle")


@given(events=EVENTS, relays=st.integers(2, 4))
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
@pytest.mark.usefixtures("subscribers")
async def test_property_order_per_aggregate(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, events: list[tuple[int, int]], relays: int
) -> None:
    with db.admin() as conn:  # رویدادهای پشت سر رویداد مرده از مثال پیش مانده‌اند
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("DELETE FROM core.outbox_delivery")
    aggregates = [uuid7() for _ in range(3)]
    published: dict[UUID, list[str]] = defaultdict(list)
    left: dict[str, int] = {}
    for number, (which, fails) in enumerate(events):
        text = f"{number}"
        await publish(tenant_a, text, aggregate_id=aggregates[which])
        published[aggregates[which]].append(text)
        left[text] = fails

    ordered, free = Consumer(left), Consumer(left)
    with capture_logs():  # صدها شکست خواسته
        await run_to_the_end(db, db_router, {"t.ordered": ordered, "t.free": free}, relays)
    for aggregate, texts in published.items():
        dead = next((i for i, t in enumerate(texts) if left[t] >= MAX_ATTEMPTS), len(texts))
        # تا نخستین رویداد مرده به ترتیب؛ پس از آن هیچ، تا مدیر آن را دوباره به صف بگذارد
        assert [t for a, t in ordered.committed if a == aggregate] == texts[:dead]
    assert sorted(t for _, t in free.committed) == sorted(t for t, n in left.items() if n < MAX_ATTEMPTS)

    states = rows(
        db,
        "SELECT d.subscriber, d.status, e.payload->>'text' AS text FROM core.outbox_delivery d"
        " JOIN core.outbox_event e ON e.id = d.event_id WHERE d.aggregate_id = ANY (%s) AND d.subscriber LIKE 't.%%'",
        aggregates,
    )
    for row in states:
        consumer = ordered if row["subscriber"] == "t.ordered" else free
        delivered = row["text"] in {t for _, t in consumer.committed}
        assert (row["status"] == "done") is delivered
        if not delivered and row["subscriber"] == "t.free":
            assert row["status"] == "dead"
