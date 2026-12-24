"""حصار lease (INV-JOB-02): کارگری که کارش را از دست داده هیچ اثری ثبت نمی‌کند."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from tests.support.database import Database
from tests.support.runtime import Bench, Note, bench, effects, expire_lease, job_row, leave_effect, make_due, rows, spec
from tests.support.tenants import SeedTenant

from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.db_errors import database_error
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.jobs import JobContext, JobResult, QueueName
from hesabketab.kernel.jobs import store as store_module
from hesabketab.kernel.jobs.runner import Outcome
from hesabketab.kernel.jobs.worker import Worker

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-JOB-02")]


class Gate:
    """کار دومرحله‌ای که در تماس بیرونی می‌ایستد؛ آزمون لحظهٔ از دست رفتن lease را خودش انتخاب می‌کند."""

    def __init__(self) -> None:
        self.reached = asyncio.Event()
        self.open = asyncio.Event()
        self.calls = 0
        self.finished = 0
        self.cancelled = 0

    async def prepare(self, uow: UnitOfWork, payload: Note, job: JobContext) -> str | None:
        return payload.text or None

    async def call(self, prepared: str, job: JobContext) -> str:
        self.calls += 1
        self.reached.set()
        try:
            await self.open.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        return prepared * 2

    async def finish(self, uow: UnitOfWork, payload: Note, prepared: str, result: str, job: JobContext) -> JobResult:
        await leave_effect(uow, payload, job)
        self.finished += 1
        return {"answer": result}


async def lose(first: Bench, second: Bench, job_id: object) -> None:
    """lease کارگر نخست تمام می‌شود، درو کار را برمی‌گرداند و کارگر دوم آن را برمی‌دارد."""
    expire_lease(first.db, job_id)  # type: ignore[arg-type]
    assert await second.store.reap() == 1
    make_due(first.db, job_id)  # type: ignore[arg-type]


async def test_completion_after_a_lost_lease_writes_nothing(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """کارگر نخست هنوز زنده است و در تماس بیرونی؛ کار به دیگری رسیده و او تمامش کرده است."""
    gate = Gate()
    chosen = spec(gate)
    first = bench(db, db_router, chosen, worker_id="slow")
    second = first.other_worker("fast")
    job_id = await first.enqueue(tenant_a, chosen, "الف")
    [claimed] = await first.claim()
    slow = asyncio.create_task(first.runner.run(claimed))
    await asyncio.wait_for(gate.reached.wait(), 10)
    await lose(first, second, job_id)
    [again] = await second.claim()
    assert (again.id, again.attempts) == (job_id, 2)
    assert again.lock_token != claimed.lock_token
    gate.open.set()
    assert await slow is Outcome.LOST
    assert effects(db, job_id) == 0
    assert job_row(db, job_id)["lease_owner"] == "fast"
    assert await second.runner.run(again) is Outcome.SUCCEEDED
    assert effects(db, job_id) == 1
    assert job_row(db, job_id)["result"] == {"answer": "الفالف"}
    assert first.reported == []


async def test_a_worker_with_a_lost_lease_does_not_even_start(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    first = bench(db, db_router, spec(), worker_id="late")
    second = first.other_worker("next")
    job_id = await first.enqueue(tenant_a, spec())
    [claimed] = await first.claim()
    await lose(first, second, job_id)
    assert await first.runner.run(claimed) is Outcome.LOST
    assert (effects(db, job_id), job_row(db, job_id)["status"]) == (0, "queued")


async def test_the_reaper_never_takes_a_job_whose_effect_is_being_written(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """lease کار تمام شده است، ولی handler ردیف کار را قفل دارد: درو رد می‌شود و اثر یک بار است."""
    inside, leave = asyncio.Event(), asyncio.Event()

    async def slow(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        await leave_effect(uow, payload, job)
        inside.set()
        await leave.wait()

    chosen = spec(slow)
    b = bench(db, db_router, chosen)
    job_id = await b.enqueue(tenant_a, chosen)
    [claimed] = await b.claim()
    expire_lease(db, job_id)
    running = asyncio.create_task(b.runner.run(claimed))
    await asyncio.wait_for(inside.wait(), 10)
    assert await b.other_worker("reaper").store.reap() == 0
    leave.set()
    assert await running is Outcome.SUCCEEDED
    assert effects(db, job_id) == 1


async def test_the_database_refuses_a_completion_with_another_token(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """لایهٔ پایگاه داده جدا از کد کارگر: توکن کهنه ← `HK_JOB_LEASE_LOST`."""

    async def steal(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        await uow.session.execute(text("SELECT set_config('app.job_lock_token', :t, true)"), {"t": str(uuid4())})

    # SET بیرون از UnitOfWork را خود engine رد می‌کند؛ پس کد handler راهی به عوض کردن توکن ندارد
    chosen = spec(steal)
    b = bench(db, db_router, chosen)
    job_id = await b.enqueue(tenant_a, chosen)
    assert [r.outcome for r in await b.work()] == [Outcome.RETRY]
    assert job_row(db, job_id)["status"] == "queued"

    async def finish_early(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        raise ProblemError(ErrorCode.JOB_LEASE_LOST)

    other = spec(finish_early, kind="core.test.stolen")
    b = bench(db, db_router, other)
    job_id = await b.enqueue(tenant_a, other)
    assert [r.outcome for r in await b.work()] == [Outcome.LOST]
    assert job_row(db, job_id)["status"] == "running"  # درو تصمیم می‌گیرد، نه کارگری که lease ندارد


async def test_heartbeat_extends_own_leases_and_reports_lost_ones(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    first = bench(db, db_router, spec(), worker_id="w1")
    second = first.other_worker("w2")
    kept, lost = [await first.enqueue(tenant_a, spec()) for _ in range(2)]
    claimed = {j.id: j.lock_token for j in await first.claim()}
    held = {token: job_id for job_id, token in claimed.items()}
    before = job_row(db, kept)["lease_expires_at"]
    await lose(first, second, lost)
    [stolen] = await second.claim()
    assert await first.store.heartbeat(held) == {claimed[lost]}
    assert job_row(db, kept)["lease_expires_at"] > before
    assert job_row(db, lost)["lease_owner"] == "w2"
    assert await second.store.heartbeat({stolen.lock_token: stolen.id}) == set()


async def test_the_worker_cancels_a_network_call_after_a_lost_lease(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    gate = Gate()
    chosen = spec(gate)
    b = bench(db, db_router, chosen, worker_id="w1")
    worker = Worker(b.store, b.runner, worker_id="w1", concurrency=2)
    job_id = await b.enqueue(tenant_a, chosen, "x")
    stop = asyncio.Event()
    running = asyncio.create_task(worker.run(stop))
    await asyncio.wait_for(gate.reached.wait(), 10)
    stop.set()  # کار تازه برندارد تا همان کار را دوباره نگیرد
    await lose(b, b.other_worker("w2"), job_id)
    await worker.beat()
    await asyncio.wait_for(running, 10)
    assert (gate.cancelled, gate.finished, worker.in_flight) == (1, 0, 0)
    row = job_row(db, job_id)
    assert (row["status"], row["attempts"]) == ("queued", 1)  # کارگر نخست به کاری که مال او نیست دست نزد


@pytest.mark.inv("INV-JOB-03")
async def test_two_workers_that_take_the_same_keys_in_opposite_order(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """دو برداشت با دو کلید هم‌روندی بن‌بست می‌شوند؛ بازندهٔ بن‌بست خطا نمی‌دهد و هر کلید یک کار در حال اجرا دارد."""
    seen: list[str | None] = []

    def remember(exc: DBAPIError) -> psycopg.Error | None:
        error = database_error(exc)
        seen.append(error.sqlstate if error else None)
        return error

    monkeypatch.setattr(store_module, "database_error", remember)
    first, second = (spec(kind=f"core.test.{q.value}", queue=q) for q in (QueueName.DEFAULT, QueueName.SYNC))
    b = bench(db, db_router, first, second)
    take = "SELECT concurrency_key FROM core.job_claim(ARRAY[%s], 'other', 1)"
    for one, other in ((first, second), (second, first)):  # کدام ردیف اول قفل می‌شود کار برنامه‌ریز پرس‌وجوست
        for chosen, key in ((one, "k0"), (one, "k0"), (other, "k1"), (other, "k1")):
            await b.enqueue(tenant_a, chosen, concurrency_key=key)
        async with await psycopg.AsyncConnection.connect(db.dsn("hk_dispatcher")) as conn:
            taken = await (await conn.execute(take, (other.queue.value,))).fetchall()
            claiming = asyncio.create_task(b.store.claim(tuple(QueueName), worker="w", limit=6))
            await asyncio.sleep(0.3)  # منتظر k1 است
            taken += await (await conn.execute(take, (one.queue.value,))).fetchall()
            await conn.commit()
            await claiming
        running = rows(db, "SELECT concurrency_key AS k FROM core.job WHERE status = 'running' ORDER BY 1")
        assert [r["k"] for r in running] in (["k0", "k1"], ["k1"])
        assert ("k1",) in taken
        with db.admin() as admin:
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute("DELETE FROM core.job")
    assert "40P01" in seen
