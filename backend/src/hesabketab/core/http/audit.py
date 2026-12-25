"""مسیرهای ممیزی (۰۲ §۷): دیدن رد کارها، راستی‌آزمایی فوری، checkpointها و خروجی قابل سنجش."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import AwareDatetime

from hesabketab.core.api.audit import (
    AuditCheckpointOut,
    AuditEntryDetail,
    AuditEntryOut,
    AuditExportIn,
    AuditService,
    AuditVerifyIn,
)
from hesabketab.core.api.jobs import JobOut, JobService
from hesabketab.core.infra.tables_audit import AUDIT_CHECKPOINT, AUDIT_LOG
from hesabketab.core.jobs.audit import request_verification
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route
from hesabketab.kernel.ratelimit import RateClass

__all__ = ["router"]

router = APIRouter(tags=["core"])
_audit = AuditService()
_jobs = JobService()
_L = AUDIT_LOG.c

ENTRIES = KeysetQuery(
    SortSpec({"occurred_at": _L.occurred_at, "seq": _L.seq}, id=_L.id, default="-occurred_at"),
    FilterSpec(
        {
            "actor_user_id": choice(_L.actor_user_id, UUID, nullable=True),
            "actor_kind": choice(_L.actor_kind, str),
            "action": choice(_L.action, str),
            "resource_type": choice(_L.resource_type, str, nullable=True),
            "resource_id": choice(_L.resource_id, UUID, nullable=True),
            "company_id": choice(_L.company_id, UUID, nullable=True),
            "branch_id": choice(_L.branch_id, UUID, nullable=True),
            "outcome": choice(_L.outcome, Literal["success", "denied", "failed"]),
            "request_id": choice(_L.request_id, str, nullable=True),
            "impersonation_session_id": choice(_L.impersonation_session_id, UUID, nullable=True),
            "occurred_at": ranged(_L.occurred_at, AwareDatetime),
        }
    ),
)
CHECKPOINTS = KeysetQuery(
    SortSpec({"verified_at": AUDIT_CHECKPOINT.c.verified_at}, id=AUDIT_CHECKPOINT.c.id, default="-verified_at"),
    FilterSpec({"result": choice(AUDIT_CHECKPOINT.c.result, Literal["ok", "broken"])}),
)


@router.get("/core/audit-log", operation_id="core_audit_log_list")
@hk_route(permission="core.audit.read", tx=TxMode.READ)
async def list_audit_log(
    uow: Uow,
    req: Annotated[ListRequest, Depends(ENTRIES.request)],
    outside_business_hours: Annotated[
        bool | None,
        Query(description="Only what happened outside (true) or inside (false) the business hours of its branch."),
    ] = None,
) -> Page[AuditEntryOut]:
    """Who did what and when. Entries of companies and branches outside your scope are not listed."""
    stmt = await _audit.list_entries(uow, outside_business_hours=outside_business_hours)
    return await ENTRIES.page(uow, stmt, req, AuditEntryOut.from_row)


@router.get("/core/audit-log/{id}", operation_id="core_audit_log_get")
@hk_route(permission="core.audit.read", tx=TxMode.READ)
async def get_audit_entry(uow: Uow, id: UUID) -> AuditEntryDetail:
    """One entry with its details and hashes."""
    return await _audit.get(uow, id)


@router.post("/core/audit/verify", operation_id="core_audit_verify", status_code=status.HTTP_202_ACCEPTED)
@hk_route(permission="core.audit.verify", tx=TxMode.WRITE)
async def verify_audit(uow: Uow, body: AuditVerifyIn, response: Response) -> JobOut:
    """Queue a check that no audit entry was changed or removed. Follow the job; its result is a new checkpoint."""
    job = await _jobs.get(uow, await request_verification(uow, body))
    response.headers["Location"] = f"/api/v1/core/jobs/{job.id}"
    return job


@router.get("/core/audit/checkpoints", operation_id="core_audit_checkpoint_list")
@hk_route(permission="core.audit.read", tx=TxMode.READ)
async def list_checkpoints(
    uow: Uow, req: Annotated[ListRequest, Depends(CHECKPOINTS.request)]
) -> Page[AuditCheckpointOut]:
    """Verification results, each with the places outside this system that keep its hash."""
    return await CHECKPOINTS.page(uow, _audit.checkpoints(), req, AuditCheckpointOut.from_row)


@router.post(
    "/core/audit/exports",
    operation_id="core_audit_export",
    response_class=Response,
    responses={200: {"content": {"application/x-ndjson": {"schema": {"type": "string"}}}}},
)
@hk_route(permission="core.audit.export", tx=TxMode.WRITE, idempotency=Idem.NONE, rate_class=RateClass.REPORT)
async def export_audit(uow: Uow, body: AuditExportIn) -> Response:
    """Entries as JSON lines with their canonical text and hashes, so an auditor can verify them without this system.

    One file has at most 20,000 entries. When the last line says `more: true`, ask again from the next `from_seq`.
    """
    content = await _audit.export(uow, body)
    name = f"audit-{body.from_seq}.ndjson"
    headers = {"Content-Disposition": f'attachment; filename="{name}"'}
    return Response(content, media_type="application/x-ndjson", headers=headers)
