"""فرایندهای واقعی `hk worker` و `hk scheduler` که در لحظهٔ سخت با SIGKILL و SIGTERM کشته می‌شوند."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from tests.support.database import Database
from tests.support.runtime import Bench, bench, deliveries, effects, job_row, make_due, publish, rows
from tests.support.tenants import SeedTenant, ctx_for
from tests.support.worker_process import CALL, FOLLOW_UP, PLAIN, STUCK, Trial, terminate, trial

from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.jobs import JobRegistry, ScheduleService

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]


@pytest.fixture
def processes(db: Database, tmp_path: Path) -> Iterator[Trial]:
    with trial(db, tmp_path) as running:
        yield running


@pytest.fixture
def b(db: Database, db_router: DbRouter) -> Bench:
    return bench(db, db_router, PLAIN, STUCK, CALL)


async def until(processes: Trial, check: Callable[[], Any], timeout_s: float = 30.0) -> None:
    try:
        async with asyncio.timeout(timeout_s):
            while not check():  # noqa: ASYNC110 — فرایند دیگر رویدادی به این حلقه نمی‌دهد
                await asyncio.sleep(0.02)
    except TimeoutError:
        pytest.fail(f"timed out; the processes wrote:\n{processes.log()[-6000:]}")


def leases_run_out(db: Database) -> int:
    """شصت ثانیه گذشت. ردیفی که تراکنش زنده قفلش کرده دست نمی‌خورد، درست مثل تمدید و درو."""
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        return conn.execute(
            "UPDATE core.job SET lease_expires_at = now() - interval '1 second' WHERE id IN"
            " (SELECT id FROM core.job WHERE status = 'running' FOR UPDATE SKIP LOCKED)"
        ).rowcount


def a_minute_later(db: Database) -> None:
    """پایان lease کارگر مرده، نوبت بعدی درو و پایان مکث پیش از تلاش دوباره."""
    leases_run_out(db)
    with db.connect("hk_dispatcher") as conn:
        conn.execute("SELECT core.job_reap_expired(500)")
    with db.admin() as conn:
        conn.execute("UPDATE core.job SET run_after = now() WHERE status = 'queued' AND run_after > now()")


def finished(db: Database, *job_ids: UUID) -> Callable[[], bool]:
    return lambda: all(job_row(db, j)["status"] == "succeeded" for j in job_ids)


@pytest.mark.inv("INV-JOB-03")
async def test_sigkill_between_the_effect_and_its_completion(
    processes: Trial, b: Bench, db: Database, tenant_a: SeedTenant
) -> None:
    job_id = await b.enqueue(tenant_a, STUCK, "الف")
    processes.hold()
    victim = processes.start("worker")
    await until(processes, lambda: processes.inside(job_id, 1))
    victim.kill()
    victim.wait()
    assert (job_row(db, job_id)["status"], effects(db, job_id)) == ("running", 0)
    await until(processes, lambda: leases_run_out(db) == 1)  # قفل ردیف با مرگ اتصال آزاد می‌شود
    processes.release()
    processes.start("scheduler")  # درو کار سیستمی زمان‌بند است
    processes.start("worker")
    await until(processes, lambda: job_row(db, job_id)["status"] == "queued")
    assert job_row(db, job_id)["last_error"]["code"] == "lease_expired"
    make_due(db, job_id)
    await until(processes, finished(db, job_id))
    assert (job_row(db, job_id)["attempts"], effects(db, job_id)) == (2, 1)
    follow_ups = "SELECT count(*) AS n FROM core.job WHERE payload->>'text' = %s"
    assert rows(db, follow_ups, f"{FOLLOW_UP}{job_id}") == [{"n": 1}]


@pytest.mark.inv("INV-JOB-03")
async def test_sigkill_in_the_middle_of_a_network_call(
    processes: Trial, b: Bench, db: Database, tenant_a: SeedTenant
) -> None:
    job_id = await b.enqueue(tenant_a, CALL, "ب")
    processes.hold()
    victim = processes.start("worker")
    await until(processes, lambda: processes.inside(job_id, 1))
    victim.kill()
    victim.wait()
    processes.release()
    leases_run_out(db)
    assert await b.store.reap() == 1
    make_due(db, job_id)
    processes.start("worker")
    await until(processes, finished(db, job_id))
    assert processes.marks("calls") == [str(job_id)] * 2  # بیرون: دست‌کم یک بار، هر بار با همان شناسه
    assert effects(db, job_id) == 1  # پایگاه داده: دقیقاً یک بار


@pytest.mark.inv("INV-JOB-05")
async def test_sigterm_waits_for_the_running_job(
    processes: Trial, b: Bench, db: Database, tenant_a: SeedTenant
) -> None:
    job_id = await b.enqueue(tenant_a, STUCK)
    processes.hold()
    worker = processes.start("worker", "--with-scheduler")
    await until(processes, lambda: processes.inside(job_id, 1))
    asyncio.get_running_loop().call_later(0.5, processes.release)
    assert await asyncio.to_thread(terminate, worker) == 0
    assert (job_row(db, job_id)["status"], effects(db, job_id)) == ("succeeded", 1)
    assert "worker_draining" in processes.log()


@pytest.mark.inv("INV-JOB-05")
async def test_sigterm_past_the_grace_time_returns_the_job(
    processes: Trial, b: Bench, db: Database, tenant_a: SeedTenant
) -> None:
    job_id = await b.enqueue(tenant_a, STUCK)
    processes.hold()
    worker = processes.start("worker", "--grace", "0")
    await until(processes, lambda: processes.inside(job_id, 1))
    assert await asyncio.to_thread(terminate, worker) == 0
    row = job_row(db, job_id)
    assert (row["status"], row["attempts"], row["lock_token"]) == ("queued", 0, None)
    assert effects(db, job_id) == 0


@pytest.mark.inv("INV-JOB-03", "INV-JOB-05")
async def test_workers_killed_at_any_moment_lose_and_repeat_nothing(
    processes: Trial, b: Bench, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    job_ids = [
        await b.enqueue(tenant, kind, str(i))
        for i in range(30)
        for tenant in (tenant_a, tenant_b)
        for kind in (PLAIN, CALL)
    ]
    aggregate = await publish(tenant_a, *(str(i) for i in range(20)))
    for delay in (0.0, 0.05, 0.11, 0.02):
        victim = processes.start("worker", "--concurrency", "3")
        before = _succeeded(db)
        await until(processes, lambda before=before: _succeeded(db) > before)  # type: ignore[misc]
        await asyncio.sleep(delay)
        victim.kill()
        victim.wait()
        # سه کارگر مرده می‌توانند هر چهار جای هر دو مستأجر را تا پایان lease پر نگه دارند (سقف هر مستأجر در صف)
        a_minute_later(db)
    left = len(job_ids) - _succeeded(db)
    assert left > 0, "every job finished before the last kill; the trial proved nothing"
    last = processes.start("worker")

    def recovered() -> bool:
        a_minute_later(db)
        return _succeeded(db) == len(job_ids)

    await until(processes, recovered, 60)
    assert {effects(db, job_id) for job_id in job_ids} == {1}
    assert await asyncio.to_thread(terminate, last) == 0
    assert {d["status"] for d in deliveries(db, "uplink") if d["aggregate_id"] == aggregate} == {"pending"}


@pytest.mark.inv("INV-OPS-05", "INV-JOB-07")
async def test_three_schedulers_fire_a_late_schedule_once(
    processes: Trial, db: Database, tenant_a: SeedTenant, db_router: DbRouter
) -> None:
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        schedule_id = await ScheduleService(JobRegistry([PLAIN])).ensure(
            uow, code="t.nightly", kind=PLAIN.kind, cron="0 6 * * *", is_system=True
        )
    schedulers = [processes.start("scheduler") for _ in range(3)]
    await until(processes, lambda: processes.log().count("process_started") == 3)  # هر سه در حلقه، نه فقط تندترین
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE core.job_schedule SET next_fire_at = now() - interval '2 days'")
    fired = "SELECT id, status FROM core.job WHERE schedule_id = %s"
    await until(processes, lambda: rows(db, fired, schedule_id))
    await until(processes, lambda: len(rows(db, "SELECT 1 FROM core.system_task_run WHERE outcome IS NOT NULL")) >= 3)
    schedulers[0].kill()
    for scheduler in schedulers[1:]:
        assert await asyncio.to_thread(terminate, scheduler) == 0
    assert len(rows(db, fired, schedule_id)) == 1
    repeated = "SELECT task, fire_at FROM core.system_task_run GROUP BY task, fire_at HAVING count(*) > 1"
    assert rows(db, repeated) == []


async def test_a_worker_without_the_dispatcher_role_refuses_to_start(processes: Trial) -> None:
    process = processes.start("worker", HK_DB__URL_DISPATCHER="")
    assert await asyncio.to_thread(process.wait, 30) not in {0, None}
    assert "url_dispatcher" in processes.log()


def _succeeded(db: Database) -> int:
    return int(rows(db, "SELECT count(*) AS n FROM core.job WHERE status = 'succeeded'")[0]["n"])
