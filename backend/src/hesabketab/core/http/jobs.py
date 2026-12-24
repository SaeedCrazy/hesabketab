"""کار پس‌زمینه، زمان‌بندی و جریان اعلان بی‌درنگ (۰۲ §۷، ۰۱ §۵-۱۰)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from pydantic import AwareDatetime

from hesabketab.core.api.jobs import (
    JobOut,
    JobService,
    JobStatus,
    ScheduleAdminService,
    ScheduleIn,
    ScheduleOut,
    SchedulePatch,
)
from hesabketab.core.infra.tables_jobs import JOB, JOB_SCHEDULE
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.authorizer import current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Uow, hk_route
from hesabketab.kernel.sse import TOPICS, SseResponse, current_sse_hub, sse_lifespan

__all__ = ["router", "stream_router"]

router = APIRouter(tags=["core"])
stream_router = APIRouter(tags=["core"], lifespan=sse_lifespan)

_jobs = JobService()
_schedules = ScheduleAdminService()
MAX_TOPICS = 20

JOBS = KeysetQuery(
    SortSpec({"created_at": JOB.c.created_at}, id=JOB.c.id, default="-created_at"),
    FilterSpec(
        {
            "status": choice(JOB.c.status, JobStatus),
            "kind": choice(JOB.c.kind, str),
            "created_by": choice(JOB.c.created_by, UUID, nullable=True),
            "schedule_id": choice(JOB.c.schedule_id, UUID, nullable=True),
            "created_at": ranged(JOB.c.created_at, AwareDatetime),
        }
    ),
)
SCHEDULES = KeysetQuery(
    SortSpec({"next_fire_at": JOB_SCHEDULE.c.next_fire_at}, id=JOB_SCHEDULE.c.id, default="next_fire_at"),
    FilterSpec({"kind": choice(JOB_SCHEDULE.c.kind, str), "is_enabled": choice(JOB_SCHEDULE.c.is_enabled, bool)}),
)


@router.get("/core/jobs", operation_id="core_job_list")
@hk_route(permission="core.job.read", tx=TxMode.READ)
async def list_jobs(uow: Uow, req: Annotated[ListRequest, Depends(JOBS.request)]) -> Page[JobOut]:
    """Jobs you started, or every job of the tenant with `core.job.read_all`."""
    return await JOBS.page(uow, await _jobs.visible(uow), req, JobOut.from_row)


@router.get("/core/jobs/{id}", operation_id="core_job_get")
@hk_route(permission="core.job.read", tx=TxMode.READ)
async def get_job(uow: Uow, id: UUID) -> JobOut:
    """A queued job of an inactive tenant has `blocked_reason = tenant_<status>` and runs after reactivation."""
    return await _jobs.get(uow, id)


@router.post("/core/jobs/{id}/cancel", operation_id="core_job_cancel")
@hk_route(permission="core.job.cancel", tx=TxMode.WRITE)
async def cancel_job(uow: Uow, id: UUID) -> JobOut:
    """Cancel a queued, failed or dead job. A running job cannot be cancelled."""
    return await _jobs.cancel(uow, id)


@router.post("/core/jobs/{id}/requeue", operation_id="core_job_requeue")
@hk_route(permission="core.job.manage", tx=TxMode.WRITE)
async def requeue_job(uow: Uow, id: UUID) -> JobOut:
    """Run a failed or dead job again; the attempt count starts from zero."""
    return await _jobs.requeue(uow, id)


@router.get("/core/schedules", operation_id="core_schedule_list")
@hk_route(permission="core.schedule.manage", tx=TxMode.READ)
async def list_schedules(uow: Uow, req: Annotated[ListRequest, Depends(SCHEDULES.request)]) -> Page[ScheduleOut]:
    """Schedules of the tenant. Schedules owned by the system are not listed."""
    return await SCHEDULES.page(uow, _schedules.listing(), req, ScheduleOut.from_row)


@router.post("/core/schedules", operation_id="core_schedule_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission="core.schedule.manage", tx=TxMode.WRITE)
async def create_schedule(uow: Uow, body: ScheduleIn) -> ScheduleOut:
    """Schedule a job kind that allows it. `jalali_filter` keeps only matching Jalali days (for example month end)."""
    return await _schedules.create(uow, body)


@router.patch("/core/schedules/{id}", operation_id="core_schedule_update")
@hk_route(permission="core.schedule.manage", tx=TxMode.WRITE)
async def update_schedule(uow: Uow, id: UUID, body: SchedulePatch, expected_version: IfMatch) -> ScheduleOut:
    """Change or switch a schedule. A schedule that is switched on again skips the runs it missed."""
    return await _schedules.update(uow, id, body, expected_version=expected_version)


@stream_router.get(
    "/events/stream",
    operation_id="core_event_stream",
    response_class=Response,
    responses={200: {"content": {"text/event-stream": {"schema": {"type": "string"}}}}},
)
@hk_route(permission=None, tx=TxMode.READ)
async def stream_events(
    request: Request,
    uow: Uow,
    topics: Annotated[str, Query(max_length=400, description="Comma separated topic names.", examples=["jobs"])],
    last_event_id: Annotated[str | None, Header(max_length=64)] = None,
) -> Response:
    """Server-sent events: which resource changed, never its data. A message is `{topic, key, version}`.

    The first event `ready` lists the topics you may read. `event: resync` means messages may be missing: reload what
    is open. The stream ends after a few minutes and the browser reconnects with `Last-Event-ID`.
    """
    names = {name.strip() for name in topics.split(",") if name.strip()}
    unknown = names - TOPICS.keys()
    if unknown or not 1 <= len(names) <= MAX_TOPICS:
        error = FieldError(pointer="/query/topics", code=ErrorCode.STREAM_TOPIC_UNKNOWN)
        raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])
    granted = [name for name in sorted(names) if await _may_read(uow, TOPICS[name].permission)]
    user_id = uow.ctx.principal.user_id
    if not granted or user_id is None:
        raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
    return SseResponse(
        current_sse_hub(), tenant_id=uow.tenant_id, user_id=user_id, topics=granted, last_event_id=last_event_id
    )


async def _may_read(uow: Uow, permission: str | None) -> bool:
    if permission is None:
        return True
    try:
        await current_authorizer().scope_filter(uow, permission)
    except ProblemError as exc:
        if exc.code is not ErrorCode.AUTH_FORBIDDEN:
            raise
        return False
    return True
