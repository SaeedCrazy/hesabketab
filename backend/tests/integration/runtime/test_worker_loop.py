"""حلقهٔ کارگر و رله: بیداری با NOTIFY، پرس‌وجوی دو ثانیه‌ای، تمدید lease و خاموشی آرام (۰۱ §۵-۶، §۵-۷)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs
from tests.support.database import Database
from tests.support.runtime import (
    Bench,
    Note,
    Recorder,
    bench,
    deliveries,
    effects,
    job_row,
    leave_effect,
    publish,
    relay,
    spec,
    subscribe,
)
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.app import modules_for
from hesabketab.cli.worker import WorkerOptions, _worker_parts
from hesabketab.core.jobs.jobs import DEAD_LETTER_NOTIFY, DeadLetter
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.jobs import JobContext, JobQueue, QueueName
from hesabketab.kernel.jobs import loop as loop_module
from hesabketab.kernel.jobs.runner import Outcome
from hesabketab.kernel.jobs.store import JobStore
from hesabketab.kernel.jobs.wake import Wake, listen
from hesabketab.kernel.jobs.worker import Worker
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.sse import SseHub
from hesabketab.registry import wire

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]


async def until(check: Callable[[], Any], timeout_s: float = 10.0) -> None:
    async with asyncio.timeout(timeout_s):
        while not check():  # noqa: ASYNC110 — شرط در پایگاه داده است
            await asyncio.sleep(0.01)


class Gate:
    """handlerی که داخل تراکنشش می‌ایستد تا آزمون اجازه بدهد."""

    def __init__(self) -> None:
        self.running = 0
        self.most = 0
        self.open = asyncio.Event()

    async def handle(self, uow: UnitOfWork, payload: Note, job: JobContext) -> Any:
        self.running += 1
        self.most = max(self.most, self.running)
        try:
            result = await leave_effect(uow, payload, job)
            await self.open.wait()
            return result
        finally:
            self.running -= 1


@asynccontextmanager
async def running(b: Bench, *, wake: Wake | None = None, **options: Any) -> AsyncIterator[tuple[Worker, asyncio.Event]]:
    stop = asyncio.Event()
    wake = wake or Wake()
    worker = Worker(b.store, b.runner, worker_id=b.worker_id, wake=wake, **options)
    task = asyncio.create_task(worker.run(stop))
    try:
        yield worker, stop
        stop.set()
        wake.notify()
        await asyncio.wait_for(task, 15)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_notify_wakes_the_worker_at_once(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loop_module, "POLL_S", 60.0)
    b, wake, stop = bench(db, db_router, spec()), Wake(), asyncio.Event()
    woken = wake.event()
    listening = asyncio.create_task(listen(db.dsn("hk_app"), wake, cell_id=db_router.cell_id, stop=stop))
    async with running(b, wake=wake), asyncio.timeout(10):
        await woken.wait()  # وصل شد
        started = asyncio.get_running_loop().time()
        job_id = await b.enqueue(tenant_a, spec())
        await until(lambda: job_row(db, job_id)["status"] == "succeeded")
        assert asyncio.get_running_loop().time() - started < 5
    stop.set()
    listening.cancel()
    await asyncio.gather(listening, return_exceptions=True)


@pytest.mark.inv("INV-JOB-05")
async def test_a_lost_wake_only_delays_the_job(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    """هیچ LISTENی در کار نیست؛ پرس‌وجوی دو ثانیه‌ای کار را پیدا می‌کند."""
    b = bench(db, db_router, spec())
    async with running(b):
        await asyncio.sleep(0.1)
        job_id = await b.enqueue(tenant_a, spec())
        await until(lambda: job_row(db, job_id)["status"] == "succeeded", loop_module.POLL_S + 3)


async def test_the_listener_reconnects_and_wakes(db: Database, db_router: DbRouter) -> None:
    wake, stop = Wake(), asyncio.Event()
    woken = wake.event()
    task = asyncio.create_task(listen(db.dsn("hk_app"), wake, cell_id=db_router.cell_id, stop=stop))
    async with asyncio.timeout(10):
        await woken.wait()
        woken.clear()
        with capture_logs() as logs:
            with db.admin() as conn:
                conn.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                    " WHERE application_name = 'hk-wake' AND datname = current_database()"
                )
            await woken.wait()  # وصل شدن دوباره هم یک بیداری است
        assert [entry["event"] for entry in logs] == ["wake_listener_lost"]
        woken.clear()
        with db.admin() as conn:
            conn.execute("SELECT pg_notify('hk_wake', 'another-cell')")
            conn.commit()
            await asyncio.sleep(0.2)
            assert not woken.is_set()
            conn.execute("SELECT pg_notify('hk_wake', %s)", (db_router.cell_id,))
            conn.commit()
        await woken.wait()
    stop.set()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.inv("INV-JOB-05")
async def test_concurrency_and_heavy_caps(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    light, heavy = Gate(), Gate()
    small = spec(light.handle)
    big = spec(heavy.handle, kind="core.test.heavy", queue=QueueName.HEAVY)
    b = bench(db, db_router, small, big)
    for tenant in (tenant_a, tenant_b):
        for _ in range(4):
            await b.enqueue(tenant, small)
        await b.enqueue(tenant, big)
    async with running(b, concurrency=4, heavy_cap=1) as (worker, _):
        await until(lambda: worker.in_flight == 4)
        await asyncio.sleep(0.2)
        assert (worker.in_flight, light.running + heavy.running) == (4, 4)
        light.open.set()
        heavy.open.set()
        await until(lambda: len(b.reported) == 10)
    assert light.most <= 4
    assert heavy.most <= 1
    assert {outcome for _, outcome in b.reported} == {Outcome.SUCCEEDED}


@pytest.mark.inv("INV-JOB-05")
async def test_shutdown_lets_a_running_job_finish(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    gate = Gate()
    b = bench(db, db_router, spec(gate.handle))
    job_id = await b.enqueue(tenant_a, spec())
    async with running(b, grace=timedelta(seconds=10)) as (_, stop):
        await until(lambda: gate.running == 1)
        waiting = await b.enqueue(tenant_a, spec())
        stop.set()
        asyncio.get_running_loop().call_later(0.3, gate.open.set)
    assert job_row(db, job_id)["status"] == "succeeded"
    assert job_row(db, waiting)["status"] in {"queued", "succeeded"}  # شاید پیش از سیگنال برداشته شده باشد


@pytest.mark.inv("INV-JOB-05")
async def test_shutdown_returns_an_unfinished_job_without_an_attempt(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    gate = Gate()
    b = bench(db, db_router, spec(gate.handle))
    job_id = await b.enqueue(tenant_a, spec())
    async with running(b, grace=timedelta(seconds=0)) as (_, stop):
        await until(lambda: gate.running == 1)
        stop.set()
    row = job_row(db, job_id)
    assert (row["status"], row["attempts"], row["lock_token"]) == ("queued", 0, None)
    assert effects(db, job_id) == 0
    gate.open.set()
    successor = b.other_worker("worker-2")
    assert [r.outcome for r in await successor.work()] == [Outcome.SUCCEEDED]
    assert effects(db, job_id) == 1


async def test_the_loops_survive_a_database_restart(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    b = bench(db, db_router, spec())
    async with running(b):
        first = await b.enqueue(tenant_a, spec())
        await until(lambda: job_row(db, first)["status"] == "succeeded")
        with db.admin() as conn:  # همهٔ اتصال‌های استخر یک‌باره می‌میرند
            conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE datname = current_database() AND pid <> pg_backend_pid()"
            )
        await asyncio.sleep(0.1)
        for _ in range(10):
            try:
                second = await b.enqueue(tenant_a, spec())
                break
            except Exception:  # noqa: BLE001 — استخر هنوز اتصال مرده می‌دهد
                await asyncio.sleep(0.2)
        await until(lambda: job_row(db, second)["status"] == "succeeded", 20)


async def test_the_relay_loop_delivers_and_stops(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    subscribe(db, "t.relay", "core.support_ticket.opened", ordered=True)
    recorder, stop = Recorder(), asyncio.Event()
    task = asyncio.create_task(relay(db_router, "t.relay", recorder).run(stop))
    await publish(tenant_a, "یک", "دو", "سه")
    await until(lambda: [d["status"] for d in deliveries(db, "t.relay")] == ["done"] * 3)
    assert recorder.seen == ["یک", "دو", "سه"]
    stop.set()
    await asyncio.wait_for(task, 10)


async def test_the_real_worker_tells_the_creator_at_the_start_and_the_end(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """همان بخش‌هایی که `hk worker` می‌سازد: دو خبر برای سازندهٔ کار، و هیچ خبری برای کار بی سازنده."""
    modules, hub = modules_for(Plane.DATA, Role.WORKER), SseHub()
    wire(modules)
    context = ctx_for(tenant_a.owner)
    async with unit_of_work(context, TxMode.WRITE) as uow:
        notice = DeadLetter(job_id=uow.tenant_id, kind="core.test.gone", attempts=1)
        job_id = await JobQueue().enqueue(uow, DEAD_LETTER_NOTIFY, notice)
    assert job_id is not None
    stop, wake = asyncio.Event(), Wake()
    options = WorkerOptions(queues=tuple(QueueName))
    async with hub.running():
        mine = hub.subscribe(tenant_a.id, tenant_a.owner.user_id, ["jobs"])
        async with mine as heard:
            parts = _worker_parts(modules, db_router, JobStore(db_router.dispatcher), hub, options, wake, "real", stop)
            tasks = [asyncio.create_task(part) for part in parts]
            try:
                chunks = [await asyncio.wait_for(heard.queue.get(), 10) for _ in range(2)]
            finally:
                stop.set()
                wake.notify()
                await asyncio.wait_for(asyncio.gather(*tasks), 15)
            assert heard.queue.empty()
    assert job_row(db, job_id)["status"] == "succeeded"
    assert [json.loads(chunk.split(b"data: ")[1])["key"] for chunk in chunks if chunk] == [str(job_id)] * 2
