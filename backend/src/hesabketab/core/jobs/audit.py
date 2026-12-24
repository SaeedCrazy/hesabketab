"""راستی‌آزمایی زنجیرهٔ ممیزی در پس‌زمینه (۰۲ §۵.۷، INV-AUD-06): روزانه ردیف‌های تازه، هفتگی همهٔ زنجیره."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from uuid import UUID

from hesabketab.core.api.audit import AuditService, AuditVerifyIn
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.jobs import JobContext, JobQueue, JobSpec, QueueName
from hesabketab.kernel.jobs.schedules import ScheduleService

__all__ = ["AUDIT_VERIFY", "ensure_audit_schedules", "request_verification", "run_verification"]

# زنجیرهٔ چند میلیونی در راستی‌آزمایی هفتگی کامل خوانده می‌شود
_TIMEOUT = timedelta(minutes=30)


async def run_verification(uow: UnitOfWork, payload: AuditVerifyIn, job: JobContext) -> Mapping[str, Any]:
    """checkpoint می‌سازد. زنجیرهٔ ناهمخوان کار را ناموفق نمی‌کند: خودِ نتیجه است و هشدارش جداگانه می‌رود."""
    checkpoint = await AuditService().create_checkpoint(uow, full=payload.full)
    if checkpoint is None:
        return {"checkpoint_id": None}
    return {
        "checkpoint_id": str(checkpoint.id),
        "result": checkpoint.result,
        "from_seq": checkpoint.verified_from_seq,
        "to_seq": checkpoint.seq,
        "problem_count": checkpoint.problem_count,
    }


AUDIT_VERIFY = JobSpec(
    kind="core.audit.verify",
    queue=QueueName.MAINTENANCE,
    payload_model=AuditVerifyIn,
    handler=run_verification,
    read_only_tenant="write",
    statement_timeout=_TIMEOUT,
)


async def request_verification(uow: UnitOfWork, body: AuditVerifyIn) -> UUID:
    """راستی‌آزمایی فوری به درخواست کاربر؛ شناسهٔ کار را می‌دهد. از هر نوع هم‌زمان فقط یکی در صف است."""
    key = "requested:full" if body.full else "requested:new"
    job_id = await JobQueue().enqueue(uow, AUDIT_VERIFY, body, dedupe_key=key)
    if job_id is None:
        raise ProblemError(ErrorCode.JOB_ALREADY_QUEUED)
    uow.record_audit(
        AuditEntry(
            action="core.audit.verify", resource_type="core.job", resource_id=job_id, details={"full": body.full}
        )
    )
    return job_id


async def ensure_audit_schedules(uow: UnitOfWork) -> None:
    """زمان‌بندی‌های سامانه‌ای هر مستأجر. ساخت مستأجر آن را صدا می‌زند؛ تکرارش بی‌اثر است."""
    for code, cron, full in (
        ("core.audit.verify", "40 2 * * *", False),
        ("core.audit.verify_weekly", "10 3 * * 5", True),
    ):
        await ScheduleService().ensure(
            uow, code=code, kind=AUDIT_VERIFY.kind, cron=cron, payload={"full": full}, is_system=True
        )
