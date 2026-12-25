"""پایان جلسهٔ پشتیبانی که مهلتش گذشته است (۰۲ §۵.۵): ممیزی و رویداد `core.impersonation.ended` با دلیل `expired`.

دسترسی به این کار بسته نیست: `core.impersonation_check` از همان لحظهٔ پایان مهلت هر درخواست را رد می‌کند. کار را مشترک
رویداد آغاز در صف می‌گذارد، نه خود تراکنش آغاز؛ آن تراکنش در کسب‌وکار معلق فقط همان ردیف‌هایی را می‌نویسد که بازبینی
دونفره پذیرفته است (`core.tenant_write_allowlist`، route `core.impersonation.start`).
"""

from __future__ import annotations

from uuid import UUID

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events import EventEnvelope
from hesabketab.core.api.support import SupportAccessService
from hesabketab.core.domain.support import EndReason
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs.queue import JobQueue
from hesabketab.kernel.jobs.spec import JobContext, JobSpec, QueueName

__all__ = ["IMPERSONATION_EXPIRE", "ExpireIn", "expire_session", "watch_expiry"]


class ExpireIn(Dto):
    session_id: UUID


async def expire_session(uow: UnitOfWork, payload: ExpireIn, job: JobContext) -> None:
    await SupportAccessService().end_session(uow, payload.session_id, EndReason.EXPIRED)


IMPERSONATION_EXPIRE = JobSpec(
    kind="core.impersonation.expire", queue=QueueName.MAINTENANCE, payload_model=ExpireIn, handler=expire_session
)


async def watch_expiry(uow: UnitOfWork, event: EventEnvelope) -> None:
    """مشترک `core.support.session_expiry`."""
    session_id = event.aggregate_id
    ends_at = await SupportAccessService().session_ends_at(uow, session_id)
    if ends_at is not None:
        await JobQueue().enqueue(
            uow, IMPERSONATION_EXPIRE, ExpireIn(session_id=session_id), run_after=ends_at, dedupe_key=str(session_id)
        )
