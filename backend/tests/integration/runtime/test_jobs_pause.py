"""مستأجر غیرفعال: صبر، فقط خواندن، یا نوشتن طبق فهرست مجاز (INV-JOB-08، RV-X2-09)."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from tests.support.database import Database
from tests.support.runtime import Note, bench, effects, expire_lease, job_row, leave_effect, make_due, rows, spec
from tests.support.tenants import SeedTenant, set_status

from hesabketab.app import modules_for
from hesabketab.kernel.context import TenantStatus
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs import JobContext, JobRegistry
from hesabketab.kernel.jobs.runner import Outcome
from hesabketab.kernel.modules import Plane, Role
from hesabketab.registry import resolve_ref

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-JOB-08")]
INACTIVE = [TenantStatus.READ_ONLY, TenantStatus.SUSPENDED, TenantStatus.EXPORTING]


@pytest.mark.parametrize("status", INACTIVE)
async def test_paused_job_resumes_on_active_never_dead(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, tenant_b: SeedTenant, status: TenantStatus
) -> None:
    chosen = spec(max_attempts=1)
    b = bench(db, db_router, chosen)
    waiting = await b.enqueue(tenant_a, chosen)
    other = await b.enqueue(tenant_b, chosen)
    set_status(db, tenant_a, status)
    assert [(r.job.id, r.outcome) for r in await b.work()] == [(other, Outcome.SUCCEEDED)]
    assert (job_row(db, waiting)["status"], job_row(db, waiting)["attempts"]) == ("queued", 0)
    set_status(db, tenant_a, TenantStatus.ACTIVE)
    assert [(r.job.id, r.outcome) for r in await b.work()] == [(waiting, Outcome.SUCCEEDED)]


async def test_status_change_mid_run_pauses_without_attempt(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """مستأجر وسط handler فقط‌خواندنی می‌شود: نوشتن را حصار پایگاه داده رد می‌کند و کار آخرین تلاشش را از دست نمی‌دهد."""

    async def interrupted(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        if payload.text == "یک بار" and not switched:
            switched.append(set_status(db, tenant_a, TenantStatus.READ_ONLY))
        await uow.session.execute(text("UPDATE core.company SET updated_at = updated_at"))
        await leave_effect(uow, payload, job)

    switched: list[object] = []
    chosen = spec(interrupted, max_attempts=1)
    b = bench(db, db_router, chosen)
    job_id = await b.enqueue(tenant_a, chosen, "یک بار")
    assert [r.outcome for r in await b.work()] == [Outcome.PAUSED]
    row = job_row(db, job_id)
    assert (row["status"], row["attempts"], effects(db, job_id)) == ("queued", 0, 0)
    assert row["last_error"]["code"] == "tenant_read_only"
    assert await b.work() == []
    set_status(db, tenant_a, TenantStatus.ACTIVE)
    make_due(db, job_id)
    assert [r.outcome for r in await b.work()] == [Outcome.SUCCEEDED]


async def test_status_change_between_claim_and_run_pauses(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    b = bench(db, db_router, spec(max_attempts=1))
    job_id = await b.enqueue(tenant_a, spec(max_attempts=1))
    [claimed] = await b.claim()
    set_status(db, tenant_a, TenantStatus.SUSPENDED)
    assert await b.runner.run(claimed) is Outcome.PAUSED
    row = job_row(db, job_id)
    assert (row["status"], row["attempts"], row["last_error"]["code"]) == ("queued", 0, "tenant_suspended")


async def test_reaper_pauses_the_job_of_a_dead_worker(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    b = bench(db, db_router, spec(max_attempts=1))
    job_id = await b.enqueue(tenant_a, spec(max_attempts=1))
    await b.claim()
    set_status(db, tenant_a, TenantStatus.READ_ONLY)
    expire_lease(db, job_id)
    assert await b.store.reap() == 1
    assert (job_row(db, job_id)["status"], job_row(db, job_id)["attempts"]) == ("queued", 0)


async def test_read_class_job_completes_without_business_writes(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    """ردهٔ read: handler در تراکنش READ ONLY، و نتیجه در تراکنشی که فقط `core.job` را می‌نویسد."""
    kind = "reports.sales.export"

    async def read(uow: UnitOfWork, payload: Note, job: JobContext) -> dict[str, int]:
        mode = await uow.session.scalar(text("SELECT current_setting('transaction_read_only')"))
        modes.append(str(mode))
        if payload.text == "بنویس":
            await uow.session.execute(text("UPDATE core.company SET updated_at = updated_at"))
        return {"rows": 3}

    modes: list[str] = []
    chosen = spec(read, kind=kind, read_only_tenant="read")
    b = bench(db, db_router, chosen)
    good, bad = await b.enqueue(tenant_a, chosen), await b.enqueue(tenant_a, chosen, "بنویس")
    set_status(db, tenant_a, TenantStatus.READ_ONLY)
    outcomes = {r.job.id: r.outcome for r in await b.work()}
    assert outcomes == {good: Outcome.SUCCEEDED, bad: Outcome.RETRY}  # نوشتن در ردهٔ read عیب کد است، نه مکث
    assert modes == ["on", "on"]
    assert job_row(db, good)["result"] == {"rows": 3}
    assert job_row(db, bad)["attempts"] == 1


async def test_only_allowlisted_jobs_write(db: Database, db_router: DbRouter, tenant_a: SeedTenant) -> None:
    allowed = spec(kind="tax.moadian.submit", read_only_tenant="write")
    plain = spec(kind="tax.vat.compute", read_only_tenant="write")  # در فهرست مجاز نیست؛ گفتهٔ کد کافی نیست
    b = bench(db, db_router, allowed, plain)
    first, second = await b.enqueue(tenant_a, allowed), await b.enqueue(tenant_a, plain)
    set_status(db, tenant_a, TenantStatus.READ_ONLY)
    assert [(r.job.id, r.outcome) for r in await b.work()] == [(first, Outcome.SUCCEEDED)]
    assert (effects(db, first), effects(db, second)) == (1, 0)
    assert job_row(db, second)["status"] == "queued"


async def test_every_registered_job_agrees_with_the_database_allowlist(db: Database) -> None:
    """ناهمخوانی JobSpec و `core.tenant_write_allowlist` یا کار را گیر می‌اندازد یا نوشتن بی اجازه را امید می‌دهد."""
    registry = JobRegistry.from_modules(modules_for(Plane.DATA, Role.WORKER), resolve_ref)
    assert "core.job.dead_letter_notify" in registry
    for job in registry:
        [row] = rows(
            db,
            "SELECT core.tenant_executor_allowed('job', %s, 'read_only') AS runs,"
            " core.tenant_executor_allowed('job', %s, 'read_only', true) AS writes",
            job.kind,
            job.kind,
        )
        expected = {"pause": (False, False), "read": (True, False), "write": (True, True)}[job.read_only_tenant]
        assert (row["runs"], row["writes"]) == expected, job.kind
