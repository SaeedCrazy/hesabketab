"""صف کار روی PostgreSQL واقعی: ثبت، اجرا، شکست، تکرار و مرگ (INV-JOB-01، 04، 05، INV-OPS-03)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest
from sqlalchemy import text
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.runtime import (
    Note,
    bench,
    effects,
    expire_lease,
    job_row,
    leave_effect,
    make_due,
    rows,
    spec,
)
from tests.support.tenants import SeedTenant, add_member, ctx_for

from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork, unit_of_work
from hesabketab.kernel.jobs import JobContext, JobFailed, JobQueue, QueueName, Retryable
from hesabketab.kernel.jobs.runner import Outcome

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]


class RollbackError(Exception):
    pass


# ---------------------------------------------------------------- ثبت در صف


@pytest.mark.inv("INV-JOB-01")
async def test_the_nine_queues_are_the_rows_of_the_catalog(db: Database) -> None:
    assert {r["queue"] for r in rows(db, "SELECT queue FROM core.job_queue")} == {q.value for q in QueueName}


@pytest.mark.inv("INV-JOB-01")
async def test_a_new_job_is_queued_with_its_limits_and_owner(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    chosen = spec(queue=QueueName.NOTIFY, max_attempts=4, backoff_base_s=2, backoff_cap_s=9)
    b = bench(db, db_router, chosen)
    row = job_row(db, await b.enqueue(tenant_a, chosen, "سلام", priority=5))
    assert (row["status"], row["attempts"], row["queue"], row["priority"]) == ("queued", 0, "notify", 5)
    assert (row["max_attempts"], row["backoff_base_s"], row["backoff_cap_s"]) == (4, 2, 9)
    assert row["payload"] == {"text": "سلام"}
    assert row["created_by"] == tenant_a.owner.user_id
    assert row["request_id"]


@pytest.mark.inv("INV-JOB-01")
@pytest.mark.parametrize("change", ["payload = '{}'", "kind = 'core.test.other'", "queue = 'heavy'"])
async def test_identity_and_payload_of_a_job_never_change(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, change: str
) -> None:
    b = bench(db, db_router, spec())
    job_id = await b.enqueue(tenant_a, spec(), "متن")
    with db.admin() as conn, pytest.raises(psycopg.Error, match="HK_"):
        conn.execute(f"UPDATE core.job SET {change} WHERE id = %s", (job_id,))


async def test_the_job_exists_only_if_the_command_commits(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    async def command() -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            assert await JobQueue().enqueue(uow, spec(), Note(text="x")) is not None
            raise RollbackError

    with pytest.raises(RollbackError):
        await command()
    assert rows(db, "SELECT 1 FROM core.job WHERE kind = 'core.test.note'") == []


@pytest.mark.inv("INV-JOB-05")
async def test_active_dedupe_key_is_unique_per_tenant_and_kind(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    chosen, other = spec(), spec(kind="core.test.other")
    b = bench(db, db_router, chosen, other)

    async def enqueue(tenant: SeedTenant, which: Any) -> UUID | None:
        async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
            return await JobQueue().enqueue(uow, which, Note(), dedupe_key="monthly")

    first = await enqueue(tenant_a, chosen)
    assert first is not None
    assert await enqueue(tenant_a, chosen) is None  # همان کار فعال است
    assert await enqueue(tenant_a, other) is not None
    assert await enqueue(tenant_b, chosen) is not None
    await b.work()
    assert await enqueue(tenant_a, chosen) is not None  # قبلی تمام شده است


@pytest.mark.inv("INV-JOB-05")
async def test_concurrent_enqueues_with_one_key_make_one_job(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    async def enqueue(_: int) -> UUID | None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            return await JobQueue().enqueue(uow, spec(), Note(), dedupe_key="once")

    results = await race(6, enqueue)
    assert failures(results) == []
    assert sum(r is not None for r in results) == 1


# ---------------------------------------------------------------- اجرا


@pytest.mark.inv("INV-OPS-03")
async def test_success_atomic_with_effects(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    b = bench(db, db_router, spec())
    job_id = await b.enqueue(tenant_a, spec(), "۱۴۰۵")
    [run] = await b.work()
    assert (run.job.id, run.outcome) == (job_id, Outcome.SUCCEEDED)
    row = job_row(db, job_id)
    assert (row["status"], row["attempts"], row["result"]) == ("succeeded", 1, {"text": "۱۴۰۵"})
    assert (row["lease_owner"], row["lock_token"]) == (None, None)
    assert effects(db, job_id) == 1
    assert b.reported == [(job_id, Outcome.SUCCEEDED)]
    assert await b.work() == []


@pytest.mark.inv("INV-OPS-03")
async def test_an_effect_that_fails_at_commit_leaves_the_job_unfinished(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """پایان کار و اثرش یک COMMIT دارند: خطای پس از handler هم هر دو را برمی‌گرداند."""

    async def break_later(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        await leave_effect(uow, payload, job)
        uow.record_audit(AuditEntry(action="core.test.refused"))  # نوشتنش پس از پایان handler است

    with db.admin() as conn:
        conn.execute("ALTER TABLE core.audit_log ADD CONSTRAINT t_refuse CHECK (action <> 'core.test.refused')")
    chosen = spec(break_later)
    b = bench(db, db_router, chosen)
    job_id = await b.enqueue(tenant_a, chosen)
    [run] = await b.work()
    assert run.outcome is Outcome.RETRY
    assert effects(db, job_id) == 0
    assert job_row(db, job_id)["status"] == "queued"


async def test_the_handler_sees_only_its_own_tenant(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    seen: dict[UUID, list[UUID]] = {}

    async def look(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        seen[job.tenant_id] = list(await uow.session.scalars(text("SELECT id FROM core.company")))

    chosen = spec(look)
    b = bench(db, db_router, chosen)
    await b.enqueue(tenant_a, chosen)
    await b.enqueue(tenant_b, chosen)
    assert [r.outcome for r in await b.work()] == [Outcome.SUCCEEDED] * 2
    assert seen == {tenant_a.id: [tenant_a.company_id], tenant_b.id: [tenant_b.company_id]}


# ---------------------------------------------------------------- شکست


async def test_a_failed_attempt_waits_and_then_runs_again(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    calls: list[int] = []

    async def flaky(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        calls.append(job.attempt)
        await leave_effect(uow, payload, job)
        if job.attempt == 1:
            raise ValueError("متن خطا با شمارهٔ 09120000000")

    chosen = spec(flaky, backoff_base_s=100, backoff_cap_s=100)
    b = bench(db, db_router, chosen)
    job_id = await b.enqueue(tenant_a, chosen)
    assert [r.outcome for r in await b.work()] == [Outcome.RETRY]
    [row] = rows(
        db, "SELECT status, attempts, last_error, run_after - now() AS wait FROM core.job WHERE id = %s", job_id
    )
    assert (row["status"], row["attempts"]) == ("queued", 1)
    assert timedelta(seconds=70) < row["wait"] <= timedelta(seconds=120)
    assert row["last_error"]["code"] == "core.internal.unexpected"
    assert row["last_error"]["error"] == "ValueError"
    assert "0912" not in str(row["last_error"])  # متن استثنا در پایگاه داده نمی‌ماند
    assert await b.work() == []  # هنوز وقتش نشده است
    make_due(db, job_id)
    assert [r.outcome for r in await b.work()] == [Outcome.SUCCEEDED]
    assert (calls, effects(db, job_id)) == ([1, 2], 1)
    assert job_row(db, job_id)["last_error"] is None  # کار موفق خطای تلاش پیشین را نشان نمی‌دهد


@pytest.mark.inv("INV-JOB-04", "INV-JOB-07", "INV-OPS-03")
async def test_the_last_attempt_ends_dead_with_one_notice(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    async def broken(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        raise ValueError("no")

    chosen = spec(broken, max_attempts=2)
    b = bench(db, db_router, chosen)
    job_id = await b.enqueue(tenant_a, chosen)
    assert [r.outcome for r in await b.work()] == [Outcome.RETRY]
    make_due(db, job_id)
    assert [r.outcome for r in await b.work()] == [Outcome.DEAD, Outcome.SUCCEEDED]  # دومی کار خبررسان است
    row = job_row(db, job_id)
    assert (row["status"], row["attempts"]) == ("dead", 2)
    [event] = rows(db, "SELECT * FROM core.outbox_event WHERE event_type = 'core.job.dead_lettered'")
    assert event["payload"] == {"job_id": str(job_id), "kind": chosen.kind, "attempts": 2}
    assert (event["tenant_id"], event["aggregate_id"]) == (tenant_a.id, job_id)
    [notice] = rows(db, "SELECT * FROM core.job WHERE kind = 'core.job.dead_letter_notify'")
    assert notice["dedupe_key"] == f"dead:{job_id}"
    assert notice["payload"] == {
        "job_id": str(job_id),
        "kind": chosen.kind,
        "attempts": 2,
        "error_code": "core.internal.unexpected",
    }


@pytest.mark.inv("INV-JOB-07")
async def test_the_owners_hear_once_a_day_of_each_kind_that_dies(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    """یک سرویس خراب صدها کار را با هم می‌کشد؛ مالک برای همهٔ آن‌ها یک اعلان می‌گیرد، نه صدها."""

    async def broken(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        raise ValueError("0912 000 00 00")

    many, other = (spec(broken, kind=f"core.test.{name}", max_attempts=1) for name in ("many", "other"))
    colleague = add_member(db, tenant_a, "colleague")
    b = bench(db, db_router, many, other)
    dead = [await b.enqueue(tenant_a, many) for _ in range(3)] + [await b.enqueue(tenant_a, other)]
    await b.work()
    told = rows(db, "SELECT * FROM core.notification ORDER BY created_at, id")
    assert {(n["tenant_id"], n["recipient_user_id"], n["channel"]) for n in told} == {
        (tenant_a.id, tenant_a.owner.user_id, "in_app")
    }
    assert colleague.user_id not in {n["recipient_user_id"] for n in told}
    assert [n["template_code"] for n in told] == ["core.job_dead"] * 2
    assert {n["resource_type"] for n in told} == {"core.job"}
    assert {n["resource_id"] for n in told} <= set(dead)
    assert dead[-1] in {n["resource_id"] for n in told}
    assert told[0]["rendered_body"] == "کار پردازش پس‌زمینه پس از ۱ تلاش متوقف شد."


async def test_a_business_failure_is_final_and_keeps_its_code(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    async def refuse(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        await leave_effect(uow, payload, job)
        raise JobFailed("core.export.too_large", {"limit": "100000"})

    chosen = spec(refuse)
    b = bench(db, db_router, chosen)
    job_id = await b.enqueue(tenant_a, chosen)
    assert [r.outcome for r in await b.work()] == [Outcome.FAILED]
    row = job_row(db, job_id)
    assert (row["status"], row["attempts"]) == ("failed", 1)
    assert (row["last_error"]["code"], row["last_error"]["params"]) == ("core.export.too_large", {"limit": "100000"})
    assert effects(db, job_id) == 0


async def test_the_handler_may_choose_the_delay(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    async def busy(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        raise Retryable("integrations.sms.rate_limited", after=timedelta(hours=2))

    chosen = spec(busy)
    b = bench(db, db_router, chosen)
    job_id = await b.enqueue(tenant_a, chosen)
    assert [r.outcome for r in await b.work()] == [Outcome.RETRY]
    [row] = rows(db, "SELECT run_after - now() AS wait, last_error FROM core.job WHERE id = %s", job_id)
    assert timedelta(minutes=119) < row["wait"] <= timedelta(hours=2)
    assert row["last_error"]["code"] == "integrations.sms.rate_limited"


async def test_a_job_of_a_newer_release_waits_for_a_worker_that_knows_it(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    old = bench(db, db_router)
    job_id = await old.enqueue(tenant_a, spec())
    assert [r.outcome for r in await old.work()] == [Outcome.RETRY]
    assert job_row(db, job_id)["last_error"]["code"] == "core.job.kind_unknown"
    make_due(db, job_id)
    assert [r.outcome for r in await bench(db, db_router, spec()).work()] == [Outcome.SUCCEEDED]


async def test_an_unreadable_payload_does_not_reach_the_handler(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    b = bench(db, db_router, spec())
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.job (tenant_id, queue, kind, payload) VALUES (%s, 'default', 'core.test.note', %s)",
            (tenant_a.id, '{"unknown": 1}'),
        )
    [run] = await b.work()
    assert run.outcome is Outcome.RETRY
    assert job_row(db, run.job.id)["last_error"]["code"] == "core.job.payload_invalid"


async def test_a_deadlock_is_retried_inside_the_same_attempt(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    calls: list[int] = []

    async def unlucky(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        calls.append(job.attempt)
        await leave_effect(uow, payload, job)
        if len(calls) == 1:
            await uow.session.execute(text("DO $$ BEGIN RAISE EXCEPTION 'x' USING ERRCODE = '40P01'; END $$"))

    chosen = spec(unlucky)
    b = bench(db, db_router, chosen)
    job_id = await b.enqueue(tenant_a, chosen)
    assert [r.outcome for r in await b.work()] == [Outcome.SUCCEEDED]
    assert (calls, effects(db, job_id)) == ([1, 1], 1)


# ---------------------------------------------------------------- lease و هم‌روندی


@pytest.mark.inv("INV-OPS-03")
async def test_lease_expiry_requeues(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    dead = bench(db, db_router, spec(), worker_id="dead-worker")
    job_id = await dead.enqueue(tenant_a, spec())
    assert [j.id for j in await dead.claim()] == [job_id]
    alive = dead.other_worker("alive")
    assert await alive.store.reap() == 0  # lease هنوز معتبر است
    expire_lease(db, job_id)
    assert await alive.store.reap() == 1
    row = job_row(db, job_id)
    assert (row["status"], row["attempts"], row["lease_owner"]) == ("queued", 1, None)
    make_due(db, job_id)
    assert [r.outcome for r in await alive.work()] == [Outcome.SUCCEEDED]
    assert effects(db, job_id) == 1


@pytest.mark.inv("INV-OPS-03", "INV-JOB-03")
async def test_concurrency_key_hard_guard(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    """برداشت هم‌زمان چند کارگر از کارهای یک کلید: نمایهٔ یکتا فقط به یکی می‌دهد و بقیه خالی برمی‌گردند، نه با خطا."""
    b = bench(db, db_router, spec())
    ids = [await b.enqueue(tenant_a, spec(), concurrency_key="period-1405-01") for _ in range(4)]
    free = await b.enqueue(tenant_a, spec(), run_after=None)
    claims = await race(5, lambda i: b.other_worker(f"w{i}").claim(2))
    assert failures(claims) == []
    taken = [job.id for claim in claims if not isinstance(claim, Exception) for job in claim]
    assert len(taken) == len(set(taken))
    assert len(set(taken) & set(ids)) == 1
    later = [j.id for j in await b.other_worker("later").claim(10)]
    assert set(later) & set(ids) == set()
    assert free in {*taken, *later}
