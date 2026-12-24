"""هر ترکیب صف، مستأجر، کلید هم‌روندی و کارگر: برداشت یکتا، سقف‌ها و اثر دقیقاً یک بار (INV-JOB-03، INV-JOB-05)."""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from structlog.testing import capture_logs
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.runtime import Note, bench, leave_effect, make_due, rows, spec
from tests.support.tenants import SeedTenant

from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs import JobContext, QueueName, Retryable
from hesabketab.kernel.jobs.runner import Outcome

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]
QUEUES = (QueueName.DEFAULT, QueueName.HEAVY, QueueName.SYNC)


@dataclass(frozen=True)
class Planned:
    tenant: int
    queue: QueueName
    key: str | None
    fails_first: bool


PLAN = st.lists(
    st.builds(
        Planned,
        tenant=st.integers(0, 1),
        queue=st.sampled_from(QUEUES),
        key=st.sampled_from([None, None, "کلید-۱", "کلید-۲"]),
        fails_first=st.booleans(),
    ),
    min_size=1,
    max_size=14,
)


async def _maybe_fail(uow: UnitOfWork, payload: Note, job: JobContext) -> Any:
    await asyncio.sleep(0)
    result = await leave_effect(uow, payload, job)
    if payload.text == "fails" and job.attempt == 1:
        raise Retryable("core.test.busy")
    return result


KINDS = {q: spec(_maybe_fail, kind=f"core.test.{q.value}", queue=q) for q in QUEUES}


@pytest.mark.inv("INV-JOB-03", "INV-JOB-05")
@given(plan=PLAN, workers=st.integers(2, 4), limit=st.integers(1, 6))
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
async def test_property_no_double_claim_and_caps_hold(
    db: Database,
    db_router: DbRouter,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    plan: list[Planned],
    workers: int,
    limit: int,
) -> None:
    benches = [bench(db, db_router, *KINDS.values(), worker_id=f"w{i}") for i in range(workers)]
    tenants = (tenant_a, tenant_b)
    jobs = [
        await benches[0].enqueue(
            tenants[p.tenant], KINDS[p.queue], "fails" if p.fails_first else "", concurrency_key=p.key
        )
        for p in plan
    ]
    caps = {r["queue"]: r["per_tenant_cap"] for r in rows(db, "SELECT * FROM core.job_queue")}
    outcomes: dict[Any, list[Outcome]] = {job: [] for job in jobs}

    for _ in range(4 * len(plan) + 4):
        claims = await race(workers, lambda i: benches[i].store.claim(QUEUES, worker=f"w{i}", limit=limit))
        assert failures(claims) == []
        held = [(i, job) for i, claim in enumerate(claims) if not isinstance(claim, Exception) for job in claim]
        assert max(Counter(job.id for _, job in held).values(), default=1) == 1
        running = rows(db, "SELECT tenant_id, queue, concurrency_key AS k FROM core.job WHERE status = 'running'")
        assert len(running) == len(held)
        for (_, queue), n in Counter((r["tenant_id"], r["queue"]) for r in running).items():
            assert n <= caps[queue]
        assert max(Counter((r["tenant_id"], r["k"]) for r in running if r["k"]).values(), default=1) == 1
        with capture_logs():
            done = await asyncio.gather(*(benches[i].runner.run(job) for i, job in held))
        for (_, job), outcome in zip(held, done, strict=True):
            outcomes[job.id].append(outcome)
            if outcome is Outcome.RETRY:
                make_due(db, job.id)
        if not held:
            break

    expected = {
        job: [Outcome.RETRY, Outcome.SUCCEEDED] if p.fails_first else [Outcome.SUCCEEDED]
        for job, p in zip(jobs, plan, strict=True)
    }
    assert outcomes == expected
    counted = "SELECT resource_id, count(*) AS n FROM core.audit_log WHERE resource_id = ANY (%s) GROUP BY 1"
    assert {r["resource_id"]: r["n"] for r in rows(db, counted, jobs)} == dict.fromkeys(jobs, 1)
