"""رویداد و تحویل روی PostgreSQL واقعی (INV-OBX-01، 02، 04، INV-OPS-01، 02)."""

from __future__ import annotations

import asyncio
from typing import override
from uuid import UUID

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.runtime import (
    Noted,
    Recorder,
    deliveries,
    effects,
    expire_deliveries,
    publish,
    relay,
    rows,
    subscribe,
)
from tests.support.tenants import SeedTenant, ctx_for, set_status

from hesabketab.contracts.events import EventEnvelope
from hesabketab.core.infra.jobs import TenantReader
from hesabketab.kernel.context import TenantRef, TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.events import DeliveryStore, Relay, SubscriberRegistry, run_relay_once
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.jobs import JobFailed
from hesabketab.kernel.jobs.runner import Outcome
from hesabketab.kernel.jobs.store import JobStore

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]
SUBSCRIBER = "core.test_listener"
EVENT = Noted.EVENT_TYPE


class RollbackError(Exception):
    pass


@pytest.fixture
def ordered(db: Database) -> None:
    subscribe(db, SUBSCRIBER, EVENT, ordered=True)


async def drain(chosen: object) -> list[tuple[int, Outcome]]:
    seen: list[tuple[int, Outcome]] = []
    while runs := await run_relay_once(chosen):  # type: ignore[arg-type]
        seen += [(r.delivery.event_seq, r.outcome) for r in runs]
    return seen


@pytest.mark.inv("INV-OPS-01", "INV-OBX-01")
@pytest.mark.usefixtures("ordered")
async def test_event_and_deliveries_atomic(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    subscribe(db, "core.test_second", "core.*", ordered=False)

    async def command(*, commit: bool) -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            uow.record_event(Noted(text="الف"), aggregate_type="core.support_ticket", aggregate_id=uuid7())
            if not commit:
                raise RollbackError

    with pytest.raises(RollbackError):
        await command(commit=False)
    assert deliveries(db, SUBSCRIBER) == []
    assert rows(db, "SELECT 1 FROM core.outbox_event WHERE event_type = %s", EVENT) == []
    await command(commit=True)
    [event] = rows(db, "SELECT id FROM core.outbox_event WHERE event_type = %s", EVENT)
    names = rows(db, "SELECT subscriber, status, attempts FROM core.outbox_delivery WHERE event_id = %s", event["id"])
    assert sorted((d["subscriber"], d["status"], d["attempts"]) for d in names) == [
        (SUBSCRIBER, "pending", 0),
        ("core.test_second", "pending", 0),
        ("uplink", "pending", 0),
    ]


@pytest.mark.inv("INV-OPS-01")
@pytest.mark.usefixtures("ordered")
async def test_writer_inserts_events_only(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    """تحویل را فقط تریگر پایگاه داده می‌سازد؛ بی آن تریگر هیچ تحویلی نیست."""
    with db.admin() as conn:
        conn.execute("ALTER TABLE core.outbox_event DISABLE TRIGGER trg_fanout")
    await publish(tenant_a, "الف")
    assert len(rows(db, "SELECT 1 FROM core.outbox_event WHERE event_type = %s", EVENT)) == 1
    assert deliveries(db, SUBSCRIBER) == []


@pytest.mark.inv("INV-OBX-01")
@pytest.mark.usefixtures("ordered")
async def test_an_event_is_immutable_and_survives_until_delivered(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    await publish(tenant_a, "الف")
    for role, statement in (
        ("hk_app", "UPDATE core.outbox_event SET payload = '{}'"),
        ("hk_app", "DELETE FROM core.outbox_event"),
        ("hk_dispatcher", f"DELETE FROM core.outbox_event WHERE event_type = '{EVENT}'"),
    ):
        with db.connect(role) as conn, pytest.raises(psycopg.Error):  # noqa: PT012 — زمینهٔ مستأجر جزو همان دستور است
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
            conn.execute(statement)
    assert len(rows(db, "SELECT 1 FROM core.outbox_event WHERE event_type = %s", EVENT)) == 1


@pytest.mark.inv("INV-OBX-02")
@pytest.mark.usefixtures("ordered")
async def test_a_delivery_is_done_with_its_effect(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    recorder = Recorder()
    await publish(tenant_a, "الف")
    [run] = await run_relay_once(relay(db_router, SUBSCRIBER, recorder))
    [row] = deliveries(db, SUBSCRIBER)
    assert (run.outcome, row["status"], row["attempts"]) == (Outcome.SUCCEEDED, "done", 1)
    assert effects(db, row["event_id"]) == 1
    assert (recorder.seen, await drain(relay(db_router, SUBSCRIBER, recorder))) == (["الف"], [])


@pytest.mark.inv("INV-OPS-02", "INV-OBX-02")
@pytest.mark.usefixtures("ordered")
async def test_ordered_blocks_until_head_done(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    recorder = Recorder()
    recorder.failing = {"یک"}
    chosen = relay(db_router, SUBSCRIBER, recorder)
    first = await publish(tenant_a, "یک", "دو")
    await publish(tenant_a, "سه")
    assert {o for _, o in await drain(chosen)} == {Outcome.RETRY, Outcome.SUCCEEDED}
    assert sorted(recorder.seen) == ["سه", "یک"]  # «دو» پشت «یک» مانده و aggregate دیگر آزاد است
    recorder.failing = set()
    with db.admin() as conn:
        conn.execute("UPDATE core.outbox_delivery SET next_attempt_at = now() WHERE status = 'pending'")
    await drain(chosen)
    assert [t for t in recorder.seen if t != "سه"] == ["یک", "یک", "دو"]
    [row] = rows(db, "SELECT count(*) AS n FROM core.outbox_event WHERE aggregate_id = %s", first)
    assert row["n"] == 2


@pytest.mark.inv("INV-OPS-02")
async def test_a_dead_delivery_blocks_only_its_own_aggregate(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    subscribe(db, SUBSCRIBER, EVENT, ordered=True, max_attempts=1)
    recorder = Recorder()
    recorder.failing = {"خراب"}
    chosen = relay(db_router, SUBSCRIBER, recorder)
    broken = await publish(tenant_a, "خراب", "پشت سر")
    await publish(tenant_a, "سالم")
    await publish(tenant_b, "همسایه")
    outcomes = [o for _, o in await drain(chosen)]
    assert sorted(outcomes) == [Outcome.DEAD, Outcome.SUCCEEDED, Outcome.SUCCEEDED]
    await publish(tenant_a, "دیرتر", aggregate_id=broken)
    assert await drain(chosen) == []
    states = {d["text"]: d["status"] for d in deliveries(db, SUBSCRIBER)}
    assert states == {
        "خراب": "dead", "پشت سر": "pending", "دیرتر": "pending", "سالم": "done", "همسایه": "done",
    }  # fmt: skip
    assert "پشت سر" not in recorder.seen


@pytest.mark.inv("INV-OPS-02", "INV-OBX-04")
@pytest.mark.usefixtures("ordered")
async def test_two_connections_seq_equals_commit_order(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    """تراکنش دوم همان aggregate تا COMMIT اولی منتظر می‌ماند؛ پس ترتیب `seq` همان ترتیب commit است."""
    aggregate = uuid7()
    committed: list[int] = []

    def by_seq() -> list[str]:
        sql = "SELECT payload->>'text' AS t FROM core.outbox_event WHERE aggregate_id = %s ORDER BY seq"
        return [r["t"] for r in rows(db, sql, aggregate)]

    async def produce(i: int) -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            uow.record_event(Noted(text=str(i)), aggregate_type="core.support_ticket", aggregate_id=aggregate)

            async def note() -> None:
                committed.append(i)

            uow.run_after_commit(note)

    assert failures(await race(8, produce)) == []
    recorder = Recorder()
    await drain(relay(db_router, SUBSCRIBER, recorder))
    order = rows(
        db, "SELECT payload->>'text' AS t FROM core.outbox_event WHERE aggregate_id = %s ORDER BY seq", aggregate
    )
    assert recorder.seen == [r["t"] for r in order]
    assert sorted(committed) == list(range(8))

    waiting = asyncio.Event()

    async def second() -> None:
        await waiting.wait()
        await publish(tenant_a, "دوم", aggregate_id=aggregate)

    late = asyncio.create_task(second())
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        # قفل ترتیب هنگام نوشتن رویداد گرفته می‌شود؛ این‌جا همان قفل را زودتر می‌گیریم و دیرتر commit می‌کنیم
        await uow.session.execute(
            text(
                "INSERT INTO core.outbox_event (tenant_id, event_type, aggregate_type, aggregate_id, payload)"
                " VALUES (core.current_tenant_id(), :type, 'core.support_ticket', :id, '{\"text\": \"اول\"}')"
            ),
            {"type": EVENT, "id": aggregate},
        )
        waiting.set()
        await asyncio.sleep(0.3)
        assert not late.done()
    await late
    assert by_seq()[-2:] == ["اول", "دوم"]


@pytest.mark.inv("INV-OBX-02")
@pytest.mark.usefixtures("ordered")
async def test_a_delivery_whose_lease_was_lost_is_not_completed(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """رله‌گر نخست گیر می‌کند، درو تحویل را برمی‌گرداند و دومی آن را می‌رساند؛ اثر یک بار ثبت می‌شود."""
    await publish(tenant_a, "الف")
    first, second = Recorder(), Recorder()
    slow = relay(db_router, SUBSCRIBER, first, worker="slow")
    [claimed] = await slow._store.claim([SUBSCRIBER], limit=10)
    expire_deliveries(db, SUBSCRIBER)
    assert await JobStore(db_router.dispatcher).reap() == 1
    with db.admin() as conn:
        conn.execute("UPDATE core.outbox_delivery SET next_attempt_at = now() WHERE status = 'pending'")
    [run] = await run_relay_once(relay(db_router, SUBSCRIBER, second, worker="fast"))
    assert run.outcome is Outcome.SUCCEEDED
    assert await slow._deliver(claimed, {}) is Outcome.LOST
    assert (first.seen, effects(db, claimed.event_id)) == ([], 1)


@pytest.mark.inv("INV-OBX-02")
@pytest.mark.usefixtures("ordered")
@pytest.mark.parametrize("fails", [False, True])
async def test_an_earlier_run_of_the_same_worker_cannot_finish_the_later_one(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, *, fails: bool
) -> None:
    """همان کارگر تحویلش را پس از درو دوباره برمی‌دارد؛ اجرای نخست هنوز زنده است و نباید به جای دومی بنویسد."""
    await publish(tenant_a, "الف")
    recorder = Recorder()
    recorder.failing = {"الف"} if fails else set()
    same = relay(db_router, SUBSCRIBER, recorder, worker="same")
    [early] = await same._store.claim([SUBSCRIBER], limit=10)
    expire_deliveries(db, SUBSCRIBER)
    assert await JobStore(db_router.dispatcher).reap() == 1
    with db.admin() as conn:
        conn.execute("UPDATE core.outbox_delivery SET next_attempt_at = now() WHERE status = 'pending'")
    [late] = await same._store.claim([SUBSCRIBER], limit=10)
    assert await same._deliver(early, {}) is Outcome.LOST
    [row] = deliveries(db, SUBSCRIBER)
    assert (row["status"], row["attempts"], effects(db, early.event_id)) == ("running", 2, 0)
    recorder.failing = set()
    assert await same._deliver(late, {}) is Outcome.SUCCEEDED
    assert effects(db, late.event_id) == 1


@pytest.mark.inv("INV-OBX-02")
@pytest.mark.usefixtures("ordered")
async def test_a_failure_is_not_written_over_the_later_run_of_the_same_worker(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """میان برگشت تراکنش handler و ثبت شکست، تحویل درو شده و همین کارگر آن را دوباره برداشته است."""
    await publish(tenant_a, "الف")
    recorder = Recorder()
    recorder.failing = {"الف"}
    same = relay(db_router, SUBSCRIBER, recorder, worker="same")

    class Reclaimed(TenantReader):
        @override
        async def find(self, conn: AsyncConnection, tenant_id: UUID, *, cell_id: str) -> TenantRef | None:
            if recorder.seen:
                expire_deliveries(db, SUBSCRIBER)
                await JobStore(db_router.dispatcher).reap()
                with db.admin() as admin:
                    admin.execute("UPDATE core.outbox_delivery SET next_attempt_at = now() WHERE status = 'pending'")
                assert len(await same._store.claim([SUBSCRIBER], limit=10)) == 1
            return await super().find(conn, tenant_id, cell_id=cell_id)

    same._tenants = Reclaimed()
    [run] = await run_relay_once(same)
    [row] = deliveries(db, SUBSCRIBER)
    assert (run.outcome, row["status"], row["attempts"]) == (Outcome.LOST, "running", 2)


@pytest.mark.inv("INV-OBX-02")
@pytest.mark.usefixtures("ordered")
async def test_an_effect_is_rolled_back_when_the_delivery_cannot_be_completed(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """lease وسط handler از دست می‌رود: `done` هیچ ردیفی را عوض نمی‌کند و اثر handler هم نمی‌ماند."""
    await publish(tenant_a, "الف")
    handled: list[str] = []

    class Slow(Recorder):
        @override
        async def handle(self, uow: UnitOfWork, event: EventEnvelope) -> None:
            await super().handle(uow, event)
            await uow.session.execute(
                text("UPDATE core.outbox_delivery SET lease_owner = 'other' WHERE event_id = :id"), {"id": event.id}
            )
            handled.append(str(event.payload["text"]))

    [run] = await run_relay_once(relay(db_router, SUBSCRIBER, Slow()))
    assert (run.outcome, handled) == (Outcome.LOST, ["الف"])
    assert effects(db, run.delivery.event_id) == 0


@pytest.mark.inv("INV-OPS-02")
@pytest.mark.usefixtures("ordered")
async def test_a_business_failure_stops_an_ordered_subscriber_visibly(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    class Refusing(Recorder):
        @override
        async def handle(self, uow: UnitOfWork, event: EventEnvelope) -> None:
            await super().handle(uow, event)
            raise JobFailed("core.job.not_retryable", {"text": str(event.payload["text"])})

    refusing = Refusing()
    await publish(tenant_a, "یک", "دو")
    chosen = relay(db_router, SUBSCRIBER, refusing)
    assert [o for _, o in await drain(chosen)] == [Outcome.DEAD]
    first, second = deliveries(db, SUBSCRIBER)
    assert (first["status"], first["attempts"], second["status"]) == ("dead", 1, "pending")
    assert (first["last_error"]["code"], first["last_error"]["params"]) == ("core.job.not_retryable", {"text": "یک"})
    assert (refusing.seen, effects(db, first["event_id"])) == (["یک"], 0)


async def test_a_busy_subscriber_does_not_hold_back_the_others(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """صف مشترکی که نامش جلوتر است همیشه پر است؛ مشترک بعدی باز هم در چند برداشت به رویدادش می‌رسد."""
    busy, quiet = "core.a_busy", "core.z_quiet"
    subscribe(db, busy, EVENT, ordered=False)
    for _ in range(3):
        await publish(tenant_a, *(str(i) for i in range(20)))
    subscribe(db, quiet, EVENT, ordered=False)
    await publish(tenant_a, "مهم")
    slow, seen = Recorder(), Recorder()
    both = Relay(
        DeliveryStore(db_router.dispatcher, worker="r"),
        SubscriberRegistry({busy: {"*": slow.handle}, quiet: {"*": seen.handle}}),
        TenantReader(),
        cell_id=db_router.cell_id,
    )
    for _ in range(2):
        await run_relay_once(both, limit=4)
    assert (seen.seen, len(slow.seen) < 60) == (["مهم"], True)


@pytest.mark.inv("INV-JOB-08")
@pytest.mark.usefixtures("ordered")
async def test_deliveries_of_an_inactive_tenant_wait(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    recorder = Recorder()
    chosen = relay(db_router, SUBSCRIBER, recorder)
    await publish(tenant_a, "الف")
    set_status(db, tenant_a, TenantStatus.READ_ONLY)
    assert await drain(chosen) == []
    set_status(db, tenant_a, TenantStatus.ACTIVE)
    [claimed] = await chosen._store.claim([SUBSCRIBER], limit=10)
    set_status(db, tenant_a, TenantStatus.SUSPENDED)  # میان برداشت و اجرا
    assert await chosen._deliver(claimed, {}) is Outcome.PAUSED
    [row] = deliveries(db, SUBSCRIBER)
    assert (row["status"], row["attempts"], row["last_error"]["code"]) == ("pending", 0, "tenant_suspended")
    set_status(db, tenant_a, TenantStatus.ACTIVE)
    assert [o for _, o in await drain(chosen)] == [Outcome.SUCCEEDED]


@pytest.mark.usefixtures("ordered")
async def test_an_event_without_a_handler_is_kept_and_reported(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:

    await publish(tenant_a, "الف")
    empty = Relay(
        DeliveryStore(db_router.dispatcher, worker="r"),
        SubscriberRegistry({SUBSCRIBER: {"core.other.*": Recorder().handle}}),
        TenantReader(),
        cell_id=db_router.cell_id,
    )
    [run] = await run_relay_once(empty)
    [row] = deliveries(db, SUBSCRIBER)
    assert (run.outcome, row["status"], row["last_error"]["code"]) == (
        Outcome.RETRY, "pending", "delivery_handler_unknown",
    )  # fmt: skip
