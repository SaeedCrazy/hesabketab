"""رساندن رویداد بی پایگاه داده: گذارها، الگوی مشترک‌ها و SQL هر گام (INV-JOB-02، INV-JOB-04، INV-JOB-08)."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from psycopg import errors as pg
from pydantic import BaseModel, Field
from sqlalchemy.exc import DBAPIError, OperationalError
from structlog.testing import capture_logs
from tests.support.runtime import Note, spec
from tests.support.runtime_fakes import TENANT, FakeTenants, FakeUow, FakeUows, Rows, Script, claimed, engine, soon

from hesabketab.contracts.events import EventEnvelope
from hesabketab.contracts.uplink.v1 import uplink_batch_id
from hesabketab.kernel.context import Principal, RequestContext, TenantStatus, TxMode, WriteScope
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.events import DeliveryStore, NoHandlerError, Relay, SubscriberRegistry, run_relay_once
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.jobs import JobFailed, JobQueue, JobRegistry, QueueName, Retryable
from hesabketab.kernel.jobs.runner import Outcome
from hesabketab.kernel.jobs.schedules import ScheduleService
from hesabketab.kernel.jobs.store import JobStore
from hesabketab.kernel.jobs.wake import Wake
from hesabketab.kernel.observability.logging import configure_logging

NOW = datetime(2026, 12, 23, 9, tzinfo=UTC)
FEED, EVENT = "core.audit_feed", "ledger.voucher.posted"
DOWN = OperationalError("x", {}, Exception())
SECRET = "0012345678"


class Strict(BaseModel):
    amount: Decimal = Field(max_digits=3)


def envelope(event_id: UUID) -> dict[str, Any]:
    return {
        "id": event_id,
        "type": EVENT,
        "version": 1,
        "tenant_id": TENANT.tenant_id,
        "company_id": None,
        "aggregate_type": "voucher",
        "aggregate_id": uuid4(),
        "occurred_at": NOW,
        "actor_user_id": None,
        "request_id": None,
        "payload": {"number": "۱۲"},
    }


class Bench:
    """یک تحویل برداشته‌شده و پاسخ‌های پایگاه داده برای هر گام."""

    def __init__(self, handler: Any = None, *, attempts: int = 1, tenant: Any = TENANT, **answers: list[Any]) -> None:
        self.event_id = uuid4()
        self.handled: list[EventEnvelope] = []

        async def record(uow: UnitOfWork, event: EventEnvelope) -> None:
            self.handled.append(event)

        row = {
            "tenant_id": TENANT.tenant_id,
            "event_id": self.event_id,
            "subscriber": FEED,
            "event_seq": 1,
            "attempts": attempts,
        }
        claims: list[Any] = [Rows([row]), Rows([])]
        dispatcher, self.outside = engine(
            {"outbox_claim": claims, "tenant_executor_allowed": answers.pop("allowed", [True])}
        )
        self.inside = Script(
            {
                "FOR UPDATE": answers.pop("lock", [1]),
                "FROM core.outbox_event": [Rows([envelope(self.event_id)])],
                "status = 'done'": answers.pop("done", [[self.event_id]]),
                "status = :status": answers.pop("settle", [[self.event_id]]),
            }
        )
        assert not answers
        self.uows = FakeUows(self.inside)
        self.wake = Wake()
        self.relay = Relay(
            DeliveryStore(dispatcher, worker="w"),
            SubscriberRegistry({FEED: {EVENT: handler or record}}),
            FakeTenants(tenant),
            cell_id="local",
            wake=self.wake,
            uow=self.uows,
        )

    async def deliver(self) -> Outcome:
        [run] = await run_relay_once(self.relay)
        assert run.delivery.event_id == self.event_id
        return run.outcome

    @property
    def settled(self) -> list[dict[str, Any]]:
        return self.inside.params("status = :status")


def raising(exc: BaseException) -> Any:
    async def handler(uow: UnitOfWork, event: EventEnvelope) -> None:
        raise exc

    return handler


@pytest.mark.inv("INV-JOB-02")
async def test_done_is_written_in_the_transaction_of_the_effect() -> None:
    b = Bench()
    assert await b.deliver() is Outcome.SUCCEEDED
    [tx] = b.uows.opened
    assert (tx.mode, tx.committed) == (TxMode.WRITE, True)
    [claim] = b.outside.params("outbox_claim")[:1]
    assert claim["p_worker"].startswith("w/")
    assert tx.scope == WriteScope.delivery(b.event_id, FEED, claim["p_worker"])
    assert [e.payload for e in b.handled] == [{"number": "۱۲"}]
    assert await run_relay_once(b.relay) == []


async def test_a_delivery_of_another_worker_is_left_alone() -> None:
    b = Bench(lock=[None])
    assert await b.deliver() is Outcome.LOST
    assert (b.handled, b.uows.opened[0].committed) == ([], False)
    b = Bench(done=[[]])  # lease وسط اجرا به کارگر دیگری رسید: اثر هم برمی‌گردد
    assert await b.deliver() is Outcome.LOST
    assert (len(b.handled), b.uows.opened[0].committed, b.settled) == (1, False, [])
    b = Bench(raising(ValueError()), settle=[[]])
    assert await b.deliver() is Outcome.LOST


@pytest.mark.inv("INV-JOB-04")
async def test_failures_are_retried_and_then_dead() -> None:
    b = Bench(raising(ValueError("شمارهٔ ملی ۰۰۱۲۳۴۵۶۷۸")), attempts=2)
    assert await b.deliver() is Outcome.RETRY
    [settled] = b.settled
    error = json.loads(settled["error"])
    assert (settled["status"], settled["refund"], error["worker"]) == ("pending", 0, "w")
    assert (error["code"], error["error"], error["attempt"]) == ("core.internal.unexpected", "ValueError", 2)
    assert "۰۰۱۲۳۴۵۶۷۸" not in settled["error"]
    assert timedelta(seconds=24) <= settled["delay"] <= timedelta(seconds=36)
    b = Bench(raising(ProblemError(ErrorCode.CONCURRENCY_STALE)), attempts=3)  # سقف این مشترک سه است
    assert await b.deliver() is Outcome.DEAD
    assert b.settled[0]["status"] == "dead"


@pytest.mark.inv("INV-JOB-04")
async def test_a_business_failure_is_dead_at_once() -> None:
    """تکرار، شکست تجاری را درست نمی‌کند و مشترک `ordered` تا پایان ۲۵ تلاش بی‌خبر می‌ایستد."""
    b = Bench(raising(JobFailed("core.job.not_retryable", {"number": "۱۲"})), attempts=1)
    assert await b.deliver() is Outcome.DEAD
    [settled] = b.settled
    error = json.loads(settled["error"])
    assert settled["status"] == "dead"
    assert (error["code"], error["params"], error["attempt"]) == ("core.job.not_retryable", {"number": "۱۲"}, 1)


async def test_a_subscriber_may_ask_for_a_later_attempt() -> None:
    b = Bench(raising(Retryable("core.job.busy", after=timedelta(minutes=7))))
    assert await b.deliver() is Outcome.RETRY
    assert (b.settled[0]["delay"], json.loads(b.settled[0]["error"])["code"]) == (timedelta(minutes=7), "core.job.busy")


async def test_a_handler_that_cancels_itself_only_fails_that_delivery() -> None:
    b = Bench(raising(asyncio.CancelledError()))  # مثلاً `await` روی وظیفه‌ای که لغو شده است
    assert await b.deliver() is Outcome.RETRY
    assert json.loads(b.settled[0]["error"])["error"] == "CancelledError"


async def test_the_end_of_the_process_is_not_a_failure_of_the_delivery() -> None:
    started = asyncio.Event()

    async def handler(uow: UnitOfWork, event: EventEnvelope) -> None:
        started.set()
        await asyncio.sleep(10)

    b = Bench(handler)
    running = asyncio.create_task(run_relay_once(b.relay))
    await asyncio.wait_for(started.wait(), 10)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    assert b.settled == []  # پس از پایان lease درو آن را برمی‌گرداند


@pytest.mark.inv("INV-SEC-02")
async def test_a_failure_leaves_no_payload_value_in_the_log(capsys: pytest.CaptureFixture[str]) -> None:
    async def handler(uow: UnitOfWork, event: EventEnvelope) -> None:
        Strict.model_validate({"amount": SECRET})

    configure_logging("INFO", "json")
    assert await Bench(handler).deliver() is Outcome.RETRY
    [line] = [x for x in capsys.readouterr().out.splitlines() if "delivery_attempt_failed" in x]
    assert SECRET not in line
    assert "amount" in line  # نام فیلد برای رفع اشکال می‌ماند


async def test_a_deadlock_while_settling_is_repeated() -> None:
    conflict = DBAPIError("x", {}, cast("Any", pg.DeadlockDetected()))
    b = Bench(raising(ValueError()))
    b.inside.answers["status = :status"] = [conflict, [b.event_id]]
    assert await b.deliver() is Outcome.RETRY
    assert len(b.settled) == 2


async def test_every_subscriber_gets_its_turn_first() -> None:
    """پایگاه داده دسته را به ترتیب نام پر می‌کند؛ پس نیم اول هر برداشت مال یک مشترک نوبتی است."""
    dispatcher, script = engine({"outbox_claim": [Rows([]) for _ in range(6)]})
    names = {name: {EVENT: raising(ValueError())} for name in ("a.feed", "b.feed", "c.feed")}
    relay = Relay(DeliveryStore(dispatcher, worker="w"), SubscriberRegistry(names), FakeTenants(), cell_id="local")
    for _ in range(3):
        assert await run_relay_once(relay, limit=10) == []
    claims = script.params("outbox_claim")
    assert sorted(c["p_subscribers"][0] for c in claims[::2]) == ["a.feed", "b.feed", "c.feed"]
    assert {(len(c["p_subscribers"]), c["p_n"]) for c in claims[::2]} == {(1, 5)}
    assert {(len(c["p_subscribers"]), c["p_n"]) for c in claims[1::2]} == {(3, 10)}


async def test_a_second_claim_that_fails_does_not_drop_the_first() -> None:
    b = Bench()
    b.outside.answers["outbox_claim"] = [b.outside.answers["outbox_claim"][0], DOWN]
    handler = b.relay._subscribers.handler(FEED, EVENT)
    b.relay._subscribers = SubscriberRegistry({name: {EVENT: handler} for name in (FEED, "z.feed")})
    assert await b.deliver() is Outcome.SUCCEEDED


@pytest.mark.inv("INV-JOB-08")
async def test_an_inactive_tenant_only_pauses() -> None:
    suspended = replace(TENANT, status=TenantStatus.SUSPENDED)
    b = Bench(tenant=suspended, allowed=[False])
    assert await b.deliver() is Outcome.PAUSED
    assert (b.handled, b.settled[0]["refund"]) == ([], 1)
    assert json.loads(b.settled[0]["error"])["code"] == "tenant_suspended"
    b = Bench(raising(ProblemError(ErrorCode.TENANT_READ_ONLY)), tenant=suspended, allowed=[True, False])
    assert await b.deliver() is Outcome.PAUSED  # وضعیت وسط اجرا عوض شد
    b = Bench(tenant=replace(TENANT, status=TenantStatus.ARCHIVED), allowed=[False])
    assert (await b.deliver(), b.settled) == (Outcome.LOST, [])
    b = Bench(tenant=None)
    assert (await b.deliver(), b.uows.opened) == (Outcome.LOST, [])


async def test_a_settlement_that_fails_is_left_to_the_reaper() -> None:
    b = Bench(raising(ValueError()), settle=[DOWN])
    with capture_logs() as logs:
        assert await b.deliver() is Outcome.LOST
    assert "delivery_settlement_failed" in {entry["event"] for entry in logs}


async def test_a_relay_without_subscribers_waits_for_the_end() -> None:
    """پایان زودهنگام آن، همهٔ `hk worker` را خاموش می‌کرد."""
    dispatcher, script = engine({})
    relay = Relay(DeliveryStore(dispatcher, worker="w"), SubscriberRegistry({}), FakeTenants(), cell_id="local")
    stop = asyncio.Event()
    running = asyncio.create_task(relay.run(stop))
    await asyncio.sleep(0.02)
    assert not running.done()
    stop.set()
    async with asyncio.timeout(1):
        await running
    assert script.asked == []


async def test_the_loop_delivers_until_the_end() -> None:
    b, stop = Bench(), asyncio.Event()
    running = asyncio.create_task(b.relay.run(stop))
    await soon(lambda: b.handled)
    stop.set()
    b.wake.notify()
    async with asyncio.timeout(1):
        await running


# ---------------------------------------------------------------- مشترک‌ها


def module(*subscriptions: tuple[str, set[str], str]) -> Any:
    return SimpleNamespace(
        event_subscriptions=[
            SimpleNamespace(subscriber=s, event_types=frozenset(t), handler=h) for s, t, h in subscriptions
        ]
    )


def test_the_most_specific_pattern_wins() -> None:
    async def wide(uow: UnitOfWork, event: EventEnvelope) -> None: ...
    async def family(uow: UnitOfWork, event: EventEnvelope) -> None: ...

    class Posted:
        async def handle(self, uow: UnitOfWork, event: EventEnvelope) -> None: ...

    targets: dict[str, Any] = {"wide": wide, "family": family, "posted": Posted()}
    registry = SubscriberRegistry.from_modules(
        [
            module(("b.feed", {"*"}, "wide"), ("b.feed", {"ledger.voucher.*"}, "family")),
            module(("b.feed", {EVENT}, "posted"), ("a.feed", {EVENT}, "wide")),
        ],
        targets.__getitem__,
    )
    assert registry.names == ("a.feed", "b.feed")
    assert registry.handler("b.feed", EVENT) == targets["posted"].handle
    assert registry.handler("b.feed", "ledger.voucher.reversed") is family
    assert registry.handler("b.feed", "sales.invoice.issued") is wide
    for unknown in (("a.feed", "sales.invoice.issued"), ("c.feed", EVENT)):
        with pytest.raises(NoHandlerError):
            registry.handler(*unknown)
    with pytest.raises(ValueError, match="two handlers"):
        SubscriberRegistry.from_modules(
            [module(("a.feed", {EVENT}, "wide")), module(("a.feed", {EVENT}, "family"))], targets.__getitem__
        )


async def test_an_event_this_version_does_not_know_waits() -> None:
    b = Bench()
    b.relay._subscribers = SubscriberRegistry({FEED: {"sales.*": raising(ValueError())}})
    assert await b.deliver() is Outcome.RETRY
    assert json.loads(b.settled[0]["error"])["code"] == "delivery_handler_unknown"


# ---------------------------------------------------------------- SQL صف


def refused(error: type[pg.Error]) -> DBAPIError:
    return DBAPIError("x", {}, cast("Any", error()))


@pytest.mark.parametrize("conflict", [pg.UniqueViolation, pg.DeadlockDetected])
async def test_two_claimers_that_collide_take_turns(conflict: type[pg.Error]) -> None:
    job = claimed()
    fields = {name: getattr(job, name) for name in type(job).__slots__}
    dispatcher, script = engine({"job_claim": [refused(conflict), Rows([fields])]})
    assert await JobStore(dispatcher).claim([QueueName.DEFAULT], worker="w", limit=9) == [job]
    assert [p["n"] for p in script.params("job_claim")] == [9, 1]
    dispatcher, _ = engine({"job_claim": [refused(conflict)]})
    assert await JobStore(dispatcher).claim([QueueName.DEFAULT], worker="w", limit=9) == []  # نوبت بعد
    dispatcher, _ = engine({"job_claim": [refused(pg.InsufficientPrivilege)]})
    with pytest.raises(DBAPIError):
        await JobStore(dispatcher).claim([QueueName.DEFAULT], worker="w", limit=9)


async def test_the_statements_carry_the_token() -> None:
    job, lost = claimed(), uuid4()
    dispatcher, script = engine(
        {
            "SELECT held.token": [[lost]],
            "SET lease_expires_at": [None],
            "tenant_executor_allowed": [True],
            "GROUP BY queue": [[("default", 2, NOW)]],
        }
    )
    store = JobStore(dispatcher, lease=timedelta(seconds=30))
    assert await store.heartbeat({job.lock_token: job.id, lost: lost}) == {lost}
    [beat] = script.params("SET lease_expires_at")
    assert beat == {"ids": [job.id, lost], "tokens": [job.lock_token, lost], "lease": timedelta(seconds=30)}
    assert await store.executor_allowed(cast("Any", script), "job", job.kind, "read_only") is True
    assert await store.lag() == [("default", 2, NOW)]

    inside = Script({"FOR UPDATE": [1, None], "'succeeded'": [job.id, None], ":status": [job.id, None]})
    uow = cast("UnitOfWork", FakeUow(RequestContext.system(TENANT, request_id="r"), inside))
    assert [await store.lock(uow, job), await store.lock(uow, job)] == [True, False]
    assert [await store.succeed(uow, job, {"b": 1, "a": "۲"}), await store.succeed(uow, job, None)] == [True, False]
    assert [p["result"] for p in inside.params("'succeeded'")] == ['{"a":"۲","b":1}', None]
    assert [await store.settle(uow, job, "failed", error={"code": "x"}) for _ in range(2)] == [True, False]
    assert {p["token"] for _, p in inside.asked} == {job.lock_token}


# ---------------------------------------------------------------- صف کردن و زمان‌بندی


def request_uow(script: Script) -> tuple[UnitOfWork, FakeUow]:
    context = RequestContext("req-7", TENANT, Principal(kind="user", user_id=uuid4()))
    uow = FakeUow(context, script)
    return cast("UnitOfWork", uow), uow


async def test_a_job_is_queued_with_the_command() -> None:
    created, script = uuid4(), Script({"INSERT INTO core.job": []})
    script.answers["INSERT INTO core.job"] = [created, None]
    uow, fake = request_uow(script)
    note = spec(max_attempts=7, backoff_base_s=5, backoff_cap_s=50)
    assert await JobQueue().enqueue(uow, note, Note(text="سلام"), dedupe_key="d", priority=5) == created
    assert await JobQueue().enqueue(uow, note, Note(text="سلام"), dedupe_key="d") is None  # همان کار در صف است
    assert fake.wakes == 1
    row = script.asked[0][1]
    assert row["created_by"] == fake.ctx.principal.user_id
    assert {k: row[k] for k in ("kind", "max_attempts", "dedupe_key", "priority", "request_id", "payload")} == {
        "kind": note.kind,
        "max_attempts": 7,
        "dedupe_key": "d",
        "priority": 5,
        "request_id": "req-7",
        "payload": '{"text":"سلام"}',
    }
    with pytest.raises(TypeError, match="takes Note"):
        await JobQueue().enqueue(uow, note, cast("Any", object()))
    with pytest.raises(ValueError, match="time zone"):
        await JobQueue().enqueue(uow, note, Note(text="x"), run_after=NOW.replace(tzinfo=None))


async def test_ensure_keeps_the_turn_unless_the_cron_changes() -> None:
    created, existing = uuid4(), uuid4()
    turn = datetime(2026, 12, 24, 4, tzinfo=UTC)
    row = {"id": existing, "cron": "30 7 * * *", "timezone": "Asia/Tehran", "last_fired_at": None, "next_fire_at": turn}
    row |= {"is_system": True, "is_enabled": True}
    script = Script(
        {
            "SELECT now()": [NOW],
            "INSERT INTO core.job_schedule": [created, None],
            "UPDATE core.job_schedule": [None],
            "FROM core.job_schedule": [Rows([row])],
        }
    )
    uow, _ = request_uow(script)
    service = ScheduleService(JobRegistry([spec()]))
    ensure: dict[str, Any] = {"code": "t.daily", "kind": "core.test.note", "payload": {"text": "x"}, "is_system": True}
    assert await service.ensure(uow, **ensure, cron="30  7 * * *") == created
    [insert] = script.params("INSERT INTO core.job_schedule")
    assert (insert["cron"], insert["next_fire_at"]) == ("30 7 * * *", turn)
    script.answers["INSERT INTO core.job_schedule"] = [None]
    assert await service.ensure(uow, **ensure, cron="30 7 * * *") == existing
    assert await service.ensure(uow, **ensure, cron="0 * * * *") == existing
    kept, moved = script.params("UPDATE core.job_schedule")
    assert (kept["next_fire_at"], moved["next_fire_at"]) == (turn, NOW + timedelta(minutes=30))  # ۱۳:۰۰ تهران


@pytest.mark.inv("INV-OPS-14")
def test_the_batch_id_depends_on_the_set_only() -> None:
    first, second = uuid4(), uuid4()
    tenant = TENANT.tenant_id
    one = uplink_batch_id(tenant, "events", [first, second])
    assert one == uplink_batch_id(tenant, "events", [first, second])
    others = {uplink_batch_id(tenant, "events", [first]), uplink_batch_id(uuid4(), "events", [first, second])}
    assert len({one} | others) == 3
