"""کارهای پس‌زمینهٔ تأیید (۰۲ §۵.۴، §۵.۱۱): بستن درخواست‌های گذشته از مهلت، و خبر به تأییدکننده و درخواست‌دهنده."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from uuid import UUID

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events import EventEnvelope
from hesabketab.contracts.events.core import ApprovalRejected, ApprovalRequested
from hesabketab.core.api.approvals import ApprovalService
from hesabketab.core.api.notifications import NotificationService, Recipient, ResourceRef
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs import JobContext, JobSpec, QueueName
from hesabketab.kernel.jobs.schedules import ScheduleService

__all__ = ["APPROVAL_EXPIRE", "ensure_approval_schedules", "expire_requests", "tell_people"]


class ExpireIn(Dto):
    """بی ورودی."""


async def expire_requests(uow: UnitOfWork, payload: ExpireIn, job: JobContext) -> Mapping[str, Any]:
    return {"expired": await ApprovalService().expire_overdue(uow)}


# در مستأجر فقط‌خواندنی متوقف می‌ماند: سند آزادشده را کسی نمی‌توانست عوض کند و مهلت پس از بازگشت سنجیده می‌شود
APPROVAL_EXPIRE = JobSpec(
    kind="core.approval.expire",
    queue=QueueName.MAINTENANCE,
    payload_model=ExpireIn,
    handler=expire_requests,
    statement_timeout=timedelta(minutes=2),
)


async def ensure_approval_schedules(uow: UnitOfWork) -> None:
    """زمان‌بندی سامانه‌ای هر مستأجر. ساخت مستأجر آن را صدا می‌زند؛ تکرارش بی‌اثر است."""
    await ScheduleService().ensure(
        uow, code="core.approval.expire", kind=APPROVAL_EXPIRE.kind, cron="*/10 * * * *", payload={}, is_system=True
    )


async def tell_people(uow: UnitOfWork, event: EventEnvelope) -> None:
    """مشترک `core.approval.notify`: باز شدن هر گام به تأییدکنندگان همان گام و رد شدن به درخواست‌دهنده.

    خبر دیررسیده دربارهٔ گامی که گذشته یا درخواستی که بسته شده فرستاده نمی‌شود. کلید تکرار، رسیدن دوبارهٔ همان رویداد را
    بی‌اثر می‌کند.
    """
    if event.type == ApprovalRequested.EVENT_TYPE:
        opened = ApprovalRequested.model_validate(event.payload)
        await _tell(uow, opened.request_id, "core.approval_needed", step_no=opened.step_no)
    else:
        rejected = ApprovalRejected.model_validate(event.payload)
        await _tell(uow, rejected.request_id, "core.approval_rejected")


async def _tell(uow: UnitOfWork, request_id: UUID, template: str, *, step_no: int | None = None) -> None:
    notice = await ApprovalService().notice(uow, request_id, step_no=step_no)
    await NotificationService().notify(
        uow,
        category="core.approval",
        template_code=template,
        params={"subject": notice.subject_ref},
        recipients=[Recipient(user_id=user_id) for user_id in notice.people],
        resource=ResourceRef("core.approval_request", request_id),
        dedupe_key=f"{template}:{request_id}:{step_no or 'end'}",
        company_id=notice.company_id,
    )
