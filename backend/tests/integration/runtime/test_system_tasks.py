"""کارهای سیستمی و زمان‌بند روی پایگاه دادهٔ واقعی (INV-OPS-05، INV-OPS-16، INV-JOB-07؛ ۰۱ §۵-۶)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.runtime import Note, bench, expire_lease, job_row, rows, spec
from tests.support.tenants import SeedTenant, ctx_for, set_status

from hesabketab.kernel.context import TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.jobs import JobRegistry, ScheduleService
from hesabketab.kernel.jobs import scheduler as scheduler_module
from hesabketab.kernel.jobs.runner import Outcome
from hesabketab.kernel.jobs.scheduler import run_scheduler_once
from hesabketab.kernel.jobs.store import JobStore
from hesabketab.kernel.jobs.system_tasks import SystemTask, kernel_tasks
from hesabketab.kernel.time.clock import SystemClock

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]
KIND = spec()
NOW = SystemClock().now


def store(router: DbRouter) -> JobStore:
    return JobStore(router.dispatcher)


async def ensure(tenant: SeedTenant, **overrides: Any) -> UUID:
    values: dict[str, Any] = {
        "code": "nightly.close",
        "kind": KIND.kind,
        "cron": "0 6 * * *",
        "is_system": False,
    } | overrides
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        return await ScheduleService(JobRegistry([KIND])).ensure(uow, **values)


def schedule(db: Database, schedule_id: UUID) -> dict[str, Any]:
    [row] = rows(db, "SELECT *, now() AS now FROM core.job_schedule WHERE id = %s", schedule_id)
    return row


def rewind(db: Database, schedule_id: UUID, moment: datetime) -> None:
    """زمان‌بند از آن لحظه تاکنون خاموش بوده است."""
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "UPDATE core.job_schedule SET next_fire_at = %s, last_fired_at = NULL WHERE id = %s", (moment, schedule_id)
        )


# ---------------------------------------------------------------- زمان‌بندی مستأجر


async def test_ensure_is_idempotent_and_keeps_the_next_turn(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    first = await ensure(tenant_a, payload={"text": "الف"})
    before = schedule(db, first)
    assert await ensure(tenant_a, payload={"text": "الف"}) == first
    assert schedule(db, first)["row_version"] == before["row_version"]
    assert before["next_fire_at"].astimezone(UTC).hour == 2  # شش صبح تهران
    assert before["next_fire_at"].astimezone(UTC).minute == 30
    assert await ensure(tenant_a, cron="0 7 * * *") == first
    after = schedule(db, first)
    assert (after["cron"], after["payload"]) == ("0 7 * * *", {"text": ""})
    assert after["next_fire_at"].astimezone(UTC).hour == 3
    with db.admin() as conn:
        conn.execute("UPDATE core.job_schedule SET is_enabled = false WHERE id = %s", (first,))
    await ensure(tenant_a, cron="0 8 * * *")
    assert schedule(db, first)["is_enabled"] is False  # انتخاب مدیر


async def test_a_system_schedule_is_never_left_switched_off(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """ردیفی که تا کنون مال مدیر بود و خاموش شده بود، پس از سیستمی شدن دیده نمی‌شود؛ پس باید روشن شود و ممیزی بماند."""
    schedule_id = await ensure(tenant_a)
    rewind(db, schedule_id, NOW() - timedelta(days=9))
    with db.admin() as conn:
        conn.execute("UPDATE core.job_schedule SET is_enabled = false")
    for _ in range(2):
        assert await ensure(tenant_a, is_system=True) == schedule_id
    row = schedule(db, schedule_id)
    assert (row["is_system"], row["is_enabled"]) == (True, True)
    assert row["next_fire_at"] > row["now"]  # نوبت‌های زمان خاموشی اجرا نمی‌شوند
    [audit] = rows(db, "SELECT details FROM core.audit_log WHERE action = 'core.schedule.manage'")
    assert json.loads(audit["details"]) == {"code": "nightly.close", "taken_by_system": True, "was_enabled": False}


async def test_modules_do_not_use_the_codes_of_the_administrator(db_router: DbRouter, tenant_a: SeedTenant) -> None:
    with pytest.raises(ValueError, match="belongs to the tenant administrator"):
        await ensure(tenant_a, code="user.nightly")


@pytest.mark.inv("INV-OPS-05", "INV-JOB-07")
async def test_two_days_of_downtime_fire_each_schedule_once(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    ids = [await ensure(tenant_a, cron="*/10 * * * *"), await ensure(tenant_b, cron="0 6 * * *")]
    for schedule_id in ids:
        rewind(db, schedule_id, NOW().replace(microsecond=0) - timedelta(days=2))
    runs = await race(4, lambda i: run_scheduler_once(store(db_router), worker_id=f"s{i}"))
    assert failures(runs) == []
    fired = [job_id for run in runs if not isinstance(run, Exception) for job_id in run.fired]
    assert len(fired) == len(set(fired)) == 2
    assert {job_row(db, j)["schedule_id"] for j in fired} == set(ids)
    for schedule_id in ids:
        row = schedule(db, schedule_id)
        assert row["next_fire_at"] > row["now"]
    assert (await run_scheduler_once(store(db_router), worker_id="again")).fired == []


async def test_a_scheduled_job_knows_its_turn(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    seen: list[datetime | None] = []

    async def remember(uow: Any, payload: Note, job: Any) -> None:
        seen.append(job.scheduled_for)

    schedule_id = await ensure(tenant_a, payload={"text": "x"})
    turn = NOW().replace(microsecond=0) - timedelta(minutes=3)
    rewind(db, schedule_id, turn)
    [job_id] = (await run_scheduler_once(store(db_router), worker_id="s")).fired
    assert job_row(db, job_id)["created_by"] == tenant_a.owner.user_id
    assert [r.outcome for r in await bench(db, db_router, spec(remember)).work()] == [Outcome.SUCCEEDED]
    assert seen == [turn]


@pytest.mark.inv("INV-JOB-08")
async def test_schedule_not_fired_while_paused(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    schedule_id = await ensure(tenant_a)
    turn = NOW() - timedelta(days=2)
    rewind(db, schedule_id, turn)
    set_status(db, tenant_a, TenantStatus.READ_ONLY)
    assert (await run_scheduler_once(store(db_router), worker_id="s")).fired == []
    assert schedule(db, schedule_id)["next_fire_at"] == turn
    set_status(db, tenant_a, TenantStatus.ACTIVE)
    assert len((await run_scheduler_once(store(db_router), worker_id="s")).fired) == 1


@pytest.mark.parametrize("batch", [100, 2])
async def test_broken_schedules_do_not_stop_the_others(
    db: Database,
    db_router: DbRouter,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    batch: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scheduler_module, "_BATCH", batch)
    never, refused = await ensure(tenant_a), await ensure(tenant_a, code="t.refused")
    nowhere = await ensure(tenant_a, code="t.nowhere", jalali_filter="month_end")
    good = [await ensure(tenant_b, code=f"t.good{i}") for i in range(3)]
    for minutes, schedule_id in enumerate([never, nowhere, good[0], refused, good[1], good[2]]):
        rewind(db, schedule_id, NOW() - timedelta(hours=5) + timedelta(minutes=minutes))
    with db.admin() as conn:
        conn.execute("UPDATE core.job_schedule SET cron = '0 0 31 9 *' WHERE id = %s", (never,))  # ۳۱ سپتامبر
        # نامی که پایگاه منطقه‌های این میزبان (دیگر) ندارد
        conn.execute("UPDATE core.job_schedule SET timezone = 'Asia/Nowhere' WHERE id = %s", (nowhere,))
        conn.execute(f"ALTER TABLE core.job ADD CONSTRAINT t_refuse CHECK (schedule_id <> '{refused}')")
    with capture_logs() as logs:
        run = await run_scheduler_once(store(db_router), worker_id="s")
    assert (len(run.fired), run.invalid) == (3, 3)
    assert {job_row(db, j)["schedule_id"] for j in run.fired} == set(good)
    assert [e["error"] for e in logs if e["event"] == "schedule_invalid"] == [
        "CronError", "CronError", "IntegrityError",
    ]  # fmt: skip
    again = await run_scheduler_once(store(db_router), worker_id="s")
    assert (again.fired, again.invalid) == ([], 3)


# ---------------------------------------------------------------- کارهای سیستمی


@pytest.mark.inv("INV-OPS-05")
async def test_a_system_task_runs_once_per_turn_with_many_schedulers(db: Database, db_router: DbRouter) -> None:
    ran: list[int] = []

    async def count(_: JobStore) -> Mapping[str, Any]:
        ran.append(1)
        return {"ok": True}

    async def broken(_: JobStore) -> Mapping[str, Any]:
        raise RuntimeError("no")

    tasks = (SystemTask("t.count", timedelta(days=1), count), SystemTask("t.broken", timedelta(days=1), broken))
    with capture_logs() as logs:
        runs = await race(4, lambda i: run_scheduler_once(store(db_router), tasks, worker_id=f"s{i}"))
    assert failures(runs) == []
    assert len(ran) == 1
    state = {r["task"]: (r["outcome"], r["detail"]) for r in rows(db, "SELECT * FROM core.system_task_run")}
    assert state == {"t.count": ("succeeded", {"ok": True}), "t.broken": ("failed", {"error": "RuntimeError"})}
    assert [entry["task"] for entry in logs if entry["event"] == "system_task_failed"] == ["t.broken"]


@pytest.mark.inv("INV-OPS-16")
async def test_system_task_run_retention(db: Database, db_router: DbRouter) -> None:
    """موفق ۷ روز، ناموفق ۹۰ روز، در حال اجرا هرگز."""
    with db.admin() as conn:
        for name, days, outcome in (
            ("t.ok_old", 8, "succeeded"),
            ("t.ok_new", 6, "succeeded"),
            ("t.failed_old", 91, "failed"),
            ("t.failed_new", 89, "failed"),
            ("t.running", 400, None),
        ):
            conn.execute(
                "INSERT INTO core.system_task_run (task, fire_at, claimed_by, finished_at, outcome)"
                " VALUES (%s, now() - make_interval(days => %s), 'w',"
                "         CASE WHEN %s::text IS NOT NULL THEN now() - make_interval(days => %s) END, %s)",
                (name, days, outcome, days, outcome),
            )
    purge = [t for t in kernel_tasks("saas") if t.name == "maintenance.purge_ephemeral"]
    assert (await run_scheduler_once(store(db_router), purge, worker_id="s")).tasks == ["maintenance.purge_ephemeral"]
    left = {r["task"] for r in rows(db, "SELECT task FROM core.system_task_run WHERE task LIKE 't.%%'")}
    assert left == {"t.ok_new", "t.failed_new", "t.running"}


async def test_the_reaper_and_the_lag_check_are_system_tasks(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    b = bench(db, db_router, KIND)
    late = await b.enqueue(tenant_a, KIND)
    with db.admin() as conn:
        conn.execute("UPDATE core.job SET run_after = now() - interval '1 hour' WHERE id = %s", (late,))
    with capture_logs() as logs:
        await run_scheduler_once(store(db_router), kernel_tasks("saas"), worker_id="s")
    detail = {r["task"]: r["detail"] for r in rows(db, "SELECT task, detail FROM core.system_task_run")}
    assert detail["ops.reap_leases"] == {"reaped": 0}
    assert detail["ops.outbox_lag_check"]["queue:default"]["waiting"] == 1
    assert detail["ops.outbox_lag_check"]["queue:default"]["lag_s"] >= 3600
    [warning] = [entry for entry in logs if entry["event"] == "queue_lag"]
    assert "queue:default" in warning["late"]
    assert "ops.clock_guard" not in detail  # فقط نصب محلی و لبه


async def test_a_clock_that_went_back_does_not_silence_the_system_tasks(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """ساعت سه روز عقب رفته است: نوبت‌های پیش رو همه پیش‌تر برداشته شده‌اند، از جمله نوبت خود نگهبان ساعت."""
    tasks = kernel_tasks("onprem")
    await run_scheduler_once(store(db_router), tasks, worker_id="s")
    b = bench(db, db_router, KIND)
    lost = await b.enqueue(tenant_a, KIND)
    await b.claim()
    expire_lease(db, lost)
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE core.deployment_info SET max_seen_at = now() + interval '3 days'")
        conn.execute("UPDATE core.system_task_run SET claimed_at = claimed_at + interval '3 days'")
        conn.execute(
            "INSERT INTO core.system_task_run (task, fire_at, claimed_by, claimed_at, finished_at, outcome)"
            " SELECT task, fire_at + n * interval '30 seconds', 's', now() + interval '3 days', now(), 'succeeded'"
            "   FROM core.system_task_run, generate_series(1, 200) AS n ON CONFLICT DO NOTHING"
        )
    with capture_logs() as logs:
        run = await run_scheduler_once(store(db_router), tasks, worker_id="s")
    assert run.tasks == [t.name for t in tasks]
    assert job_row(db, lost)["status"] == "queued"  # درو کار کرد
    alerts = [e for e in logs if e["event"] == "clock_moved_back"]
    assert {e["log_level"] for e in alerts} == {"critical"}
    assert min(e["behind_s"] for e in alerts) > 2 * 86400
    again = await run_scheduler_once(store(db_router), tasks, worker_id="s2")
    assert again.tasks == []  # پس از آن، هر نوبت باز هم فقط یک بار است


@pytest.mark.parametrize(("moved_back", "level"), [("1 hour", "warning"), ("3 days", "critical"), ("-1 hour", None)])
async def test_clock_moved_backwards_is_reported(
    db: Database, db_router: DbRouter, moved_back: str, level: str | None
) -> None:
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        done = conn.execute("UPDATE core.deployment_info SET max_seen_at = now() + %s::interval", (moved_back,))
        assert done.rowcount == 1
    guard = [t for t in kernel_tasks("onprem") if t.name == "ops.clock_guard"]
    with capture_logs() as logs:
        await run_scheduler_once(store(db_router), guard, worker_id="s")
    assert [e["log_level"] for e in logs if e["event"] == "clock_moved_back"] == ([level] if level else [])
    [row] = rows(db, "SELECT max_seen_at - now() AS ahead FROM core.deployment_info")
    if level is None:
        assert abs(row["ahead"]) < timedelta(seconds=30)  # به اکنون جلو آمد
    else:
        assert row["ahead"] > timedelta(minutes=50)  # گواه عقب‌رفتن ساعت پاک نمی‌شود
