"""کارهای خود زیرساخت کار: خبر دادن از کاری که مرده است (۰۲ §۵.۱۲، INV-JOB-07)."""

from __future__ import annotations

from uuid import UUID

import structlog

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.core import JobDeadLettered
from hesabketab.core.api.notifications import NotificationService, ResourceRef
from hesabketab.core.domain.messages import Phrase
from hesabketab.core.infra.jobs import JobRepository, announce_job
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs import JobContext, JobSpec, QueueName
from hesabketab.kernel.time.clock import SystemClock, business_date

__all__ = ["DEAD_LETTER_NOTIFY", "DeadLetter", "notify_dead_letter"]

log = structlog.get_logger(__name__)


class DeadLetter(Dto):
    """همان payload که تریگر `core.job_dead_letter_notice` می‌سازد."""

    job_id: UUID
    kind: str
    attempts: int
    error_code: str | None = None


async def notify_dead_letter(uow: UnitOfWork, payload: DeadLetter, job: JobContext) -> None:
    """رویداد دامنه، خبر به سازندهٔ کار، اعلان به مالکان و هشدار عملیاتی.

    رویداد با پایان همین کار در یک COMMIT ثبت می‌شود، پس برای هر مرگ یک بار است. خبر صفحهٔ باز این‌جاست، چون کاری که درو
    آن را مرده اعلام کرده کارگری ندارد که خبرش را بدهد. اعلان مالکان از هر نوع کار روزی یکی است: خرابی یک سرویس صدها کار
    را با هم می‌کشد. اعلان به همان کار پیوند دارد و نام فنی نوع کار فقط در صفحهٔ آن است.
    """
    uow.record_event(
        JobDeadLettered(job_id=payload.job_id, kind=payload.kind, attempts=payload.attempts),
        aggregate_type="core.job",
        aggregate_id=payload.job_id,
        company_id=None,
    )
    announce_job(uow, payload.job_id, await JobRepository().creator(uow, payload.job_id))
    await NotificationService().notify_owners(
        uow,
        category="core.system",
        template_code="core.job_dead",
        params={"kind": Phrase("core.work.background"), "attempts": payload.attempts},
        resource=ResourceRef("core.job", payload.job_id),
        dedupe_key=f"core.job_dead:{payload.kind}:{business_date(SystemClock()).isoformat()}",
    )
    log.error(
        "job_dead_lettered",
        dead_job_id=str(payload.job_id),
        kind=payload.kind,
        attempts=payload.attempts,
        code=payload.error_code,
        tenant_id=str(job.tenant_id),
    )


DEAD_LETTER_NOTIFY = JobSpec(
    kind="core.job.dead_letter_notify",
    queue=QueueName.MAINTENANCE,
    payload_model=DeadLetter,
    handler=notify_dead_letter,
    read_only_tenant="write",
)
