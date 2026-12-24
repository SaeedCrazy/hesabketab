"""میز کار زمان اجرای پس‌زمینه: کار آزمون، صف، کارگر و رله با همان کلاس‌های محصول روی پایگاه دادهٔ واقعی."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, ClassVar
from uuid import UUID

from psycopg.rows import dict_row
from tests.support.database import Database
from tests.support.tenants import Member, SeedTenant, ctx_for

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events import DomainEvent, EventEnvelope
from hesabketab.core.infra.jobs import TenantReader
from hesabketab.core.jobs.jobs import DEAD_LETTER_NOTIFY
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork, unit_of_work
from hesabketab.kernel.events import DeliveryStore, Relay, SubscriberRegistry
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.jobs import JobContext, JobQueue, JobRegistry, JobSpec, QueueName
from hesabketab.kernel.jobs.runner import JobRunner, Outcome
from hesabketab.kernel.jobs.store import LEASE, ClaimedJob, JobStore
from hesabketab.kernel.jobs.worker import JobRun, run_worker_once

EFFECT = "core.test.effect"
type Handle = Callable[[UnitOfWork, "Note", JobContext], Awaitable[Any]]


class Note(Dto):
    """payload کار آزمون."""

    text: str = ""


class Noted(DomainEvent):
    """رویداد آزمون؛ نوعش در کاتالوگ اشتراک `uplink` هست، پس پایگاه داده برایش تحویل می‌سازد."""

    EVENT_TYPE: ClassVar[str] = "core.support_ticket.opened"

    text: str = ""


async def leave_effect(uow: UnitOfWork, payload: Note, job: JobContext) -> dict[str, str]:
    """اثر قابل‌شمارش: یک ردیف ممیزی در همان تراکنش کار."""
    uow.record_audit(AuditEntry(action=EFFECT, resource_id=job.job_id, details={"text": payload.text}))
    return {"text": payload.text}


def spec(handler: Any = leave_effect, *, kind: str = "core.test.note", **overrides: Any) -> JobSpec[Note]:
    values: dict[str, Any] = {"queue": QueueName.DEFAULT, "payload_model": Note} | overrides
    return JobSpec(kind=kind, handler=handler, **values)


def rows(db: Database, sql: str, *params: Any) -> list[dict[str, Any]]:
    with db.admin() as conn, conn.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(sql, params).fetchall()


def job_row(db: Database, job_id: UUID) -> dict[str, Any]:
    [row] = rows(db, "SELECT * FROM core.job WHERE id = %s", job_id)
    return row


def effects(db: Database, job_id: UUID) -> int:
    sql = "SELECT count(*) AS n FROM core.audit_log WHERE action = %s AND resource_id = %s"
    return int(rows(db, sql, EFFECT, job_id)[0]["n"])


def expire_lease(db: Database, job_id: UUID) -> None:
    """کارگر مرده است: lease گذشته، بی دست زدن به توکن."""
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE core.job SET lease_expires_at = now() - interval '1 second' WHERE id = %s", (job_id,))


def expire_deliveries(db: Database, subscriber: str) -> None:
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "UPDATE core.outbox_delivery SET lease_expires_at = now() - interval '1 second'"
            " WHERE subscriber = %s AND status = 'running'",
            (subscriber,),
        )


def make_due(db: Database, job_id: UUID) -> None:
    """backoff تمام شده است."""
    with db.admin() as conn:
        conn.execute("UPDATE core.job SET run_after = now() WHERE id = %s AND status = 'queued'", (job_id,))


@dataclass
class Bench:
    db: Database
    router: DbRouter
    registry: JobRegistry
    worker_id: str = "worker-1"
    lease: timedelta = LEASE
    started: list[UUID] = field(default_factory=list)
    reported: list[tuple[UUID, Outcome]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.store = JobStore(self.router.dispatcher, lease=self.lease)
        self.queue = JobQueue()
        self.runner = JobRunner(
            self.registry,
            self.store,
            TenantReader(),
            worker_id=self.worker_id,
            cell_id=self.router.cell_id,
            report=self._report,
        )

    async def _report(self, job: ClaimedJob, outcome: Outcome | None) -> None:
        if outcome is None:
            self.started.append(job.id)
        else:
            self.reported.append((job.id, outcome))

    def other_worker(self, worker_id: str) -> Bench:
        return Bench(self.db, self.router, self.registry, worker_id=worker_id, lease=self.lease)

    async def enqueue(self, who: SeedTenant | Member, chosen: JobSpec[Note], text: str = "", **options: Any) -> UUID:
        member = who.owner if isinstance(who, SeedTenant) else who
        async with unit_of_work(ctx_for(member), TxMode.WRITE) as uow:
            job_id = await self.queue.enqueue(uow, chosen, Note(text=text), **options)
        assert job_id is not None
        return job_id

    async def claim(self, limit: int = 100, *queues: QueueName) -> list[ClaimedJob]:
        """تا جایی که چیزی مانده باشد؛ هر برداشت از هر (مستأجر، صف) فقط یک کار می‌دهد تا نوبت عادلانه بماند."""
        claimed: list[ClaimedJob] = []
        while len(claimed) < limit:
            more = await self.store.claim(queues or tuple(QueueName), worker=self.worker_id, limit=limit - len(claimed))
            if not more:
                break
            claimed += more
        return claimed

    async def work(self, limit: int = 100) -> list[JobRun]:
        done: list[JobRun] = []
        while len(done) < limit:
            more = await run_worker_once(self.store, self.runner, worker_id=self.worker_id)
            if not more:
                break
            done += more
        return done


def bench(db: Database, router: DbRouter, *specs: JobSpec[Any], **options: Any) -> Bench:
    return Bench(db, router, JobRegistry([*specs, DEAD_LETTER_NOTIFY]), **options)


async def publish(tenant: SeedTenant, *texts: str, aggregate_id: UUID | None = None) -> UUID:
    """رویدادهای آزمون یک aggregate در یک تراکنش؛ شناسهٔ aggregate برمی‌گردد."""
    aggregate = aggregate_id or uuid7()
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        for text in texts:
            uow.record_event(Noted(text=text), aggregate_type="core.support_ticket", aggregate_id=aggregate)
    return aggregate


def subscribe(db: Database, subscriber: str, event_type: str, *, ordered: bool, max_attempts: int = 25) -> None:
    """مشترک آزمون در کاتالوگ پایگاه داده (فقط پایگاه `fresh_db`)."""
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.event_subscriber (subscriber, ordered, max_attempts, introduced_in)"
            " VALUES (%s, %s, %s, '1.0')",
            (subscriber, ordered, max_attempts),
        )
        conn.execute(
            "INSERT INTO core.event_subscription (event_type, subscriber) VALUES (%s, %s)", (event_type, subscriber)
        )


class Recorder:
    """handler رویداد که می‌شمارد و به فرمان آزمون شکست می‌خورد."""

    def __init__(self) -> None:
        self.seen: list[str] = []
        self.failing: set[str] = set()

    async def handle(self, uow: UnitOfWork, event: EventEnvelope) -> None:
        text = str(event.payload["text"])
        self.seen.append(text)
        uow.record_audit(AuditEntry(action=EFFECT, resource_id=event.id, details={"text": text}))
        if text in self.failing:
            raise RuntimeError("the handler failed on request")


def relay(router: DbRouter, subscriber: str, recorder: Recorder, *, worker: str = "relay-1", **options: Any) -> Relay:
    return Relay(
        DeliveryStore(router.dispatcher, worker=worker, **options),
        SubscriberRegistry({subscriber: {"*": recorder.handle}}),
        TenantReader(),
        cell_id=router.cell_id,
    )


def deliveries(db: Database, subscriber: str) -> list[dict[str, Any]]:
    return rows(
        db,
        "SELECT d.*, e.payload->>'text' AS text FROM core.outbox_delivery d"
        " JOIN core.outbox_event e ON e.id = d.event_id WHERE d.subscriber = %s ORDER BY d.event_seq",
        subscriber,
    )
