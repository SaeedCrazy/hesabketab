"""مسیرهای تأیید (۰۲ §۶): سیاست‌ها، درخواست‌ها، صندوق کار تأییدکننده و تصمیم."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pydantic import AwareDatetime

from hesabketab.core.api.approvals import (
    ApprovalRequestOut,
    ApprovalRequestSummary,
    ApprovalService,
    CancelIn,
    DecisionIn,
)
from hesabketab.core.api.approvals_policies import (
    ApprovalPolicyIn,
    ApprovalPolicyOut,
    ApprovalPolicyPatch,
    ApprovalPolicyService,
)
from hesabketab.core.domain.approvals import ApprovalStatus
from hesabketab.core.infra.tables_approvals import APPROVAL_POLICY, APPROVAL_REQUEST
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_policies = ApprovalPolicyService()
_approvals = ApprovalService()
_P, _R = APPROVAL_POLICY.c, APPROVAL_REQUEST.c

POLICIES = KeysetQuery(
    SortSpec({"name": _P.name, "priority": _P.priority, "created_at": _P.created_at}, id=_P.id, default="-priority"),
    FilterSpec(
        {
            "subject_type": choice(_P.subject_type, str),
            "company_id": choice(_P.company_id, UUID, nullable=True),
            "is_active": choice(_P.is_active, bool),
        }
    ),
)
REQUESTS = KeysetQuery(
    SortSpec({"created_at": _R.created_at}, id=_R.id, default="-created_at"),
    FilterSpec(
        {
            "status": choice(_R.status, ApprovalStatus),
            "subject_type": choice(_R.subject_type, str),
            "subject_id": choice(_R.subject_id, UUID),
            "company_id": choice(_R.company_id, UUID),
            "requested_by": choice(_R.requested_by, UUID),
            "created_at": ranged(_R.created_at, AwareDatetime),
        }
    ),
)


@router.get("/core/approval-policies", operation_id="core_approval_policy_list")
@hk_route(permission="core.approval.policy.manage", tx=TxMode.READ)
async def list_approval_policies(
    uow: Uow, req: Annotated[ListRequest, Depends(POLICIES.request)]
) -> Page[ApprovalPolicyOut]:
    """Which documents need approval, and by whom."""
    return await POLICIES.page(uow, await _policies.policies(uow), req, ApprovalPolicyOut.from_row)


@router.post("/core/approval-policies", operation_id="core_approval_policy_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission="core.approval.policy.manage", tx=TxMode.WRITE)
async def create_approval_policy(uow: Uow, body: ApprovalPolicyIn) -> ApprovalPolicyOut:
    """Create a policy. Needs a second factor of the last 15 minutes. It counts for documents sent from now on."""
    return await _policies.create(uow, body)


@router.patch("/core/approval-policies/{id}", operation_id="core_approval_policy_update")
@hk_route(permission="core.approval.policy.manage", tx=TxMode.WRITE)
async def update_approval_policy(
    uow: Uow, id: UUID, body: ApprovalPolicyPatch, expected_version: IfMatch
) -> ApprovalPolicyOut:
    """Change a policy or switch it off. Requests that are already open keep the rules they started with."""
    return await _policies.update(uow, id, body, expected_version=expected_version)


@router.get("/core/approval-requests", operation_id="core_approval_request_list")
@hk_route(permission="core.approval.request.read", tx=TxMode.READ)
async def list_approval_requests(
    uow: Uow,
    req: Annotated[ListRequest, Depends(REQUESTS.request)],
    inbox: Annotated[bool, Query(description="Only requests that wait for your own decision now.")] = False,
) -> Page[ApprovalRequestSummary]:
    """Approval requests of your companies."""
    stmt = await _approvals.requests(uow, inbox=inbox)
    return await REQUESTS.page(uow, stmt, req, ApprovalRequestSummary.from_row)


@router.get("/core/approval-requests/{id}", operation_id="core_approval_request_get")
@hk_route(permission="core.approval.request.read", tx=TxMode.READ)
async def get_approval_request(uow: Uow, id: UUID) -> ApprovalRequestOut:
    """One request with its steps and the decisions so far."""
    return await _approvals.get(uow, id)


@router.post("/core/approval-requests/{id}/decisions", operation_id="core_approval_request_decide")
@hk_route(permission="core.approval.request.decide", tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def decide_approval_request(uow: Uow, id: UUID, body: DecisionIn) -> ApprovalRequestOut:
    """Approve or reject the current step. The last approval makes the document final in the same transaction. Whoever
    asked for the approval or created the document cannot decide, and neither can whoever made an API key of a service
    account that did. A point-of-sale PIN session needs a second factor of the last 15 minutes."""
    return await _approvals.decide(uow, id, body)


@router.post("/core/approval-requests/{id}/cancel", operation_id="core_approval_request_cancel")
@hk_route(permission=None, tx=TxMode.WRITE)
async def cancel_approval_request(uow: Uow, id: UUID, body: CancelIn) -> ApprovalRequestOut:
    """Take an open request back. Only whoever asked for it, or someone with `core.approval.policy.manage`. An API key
    also needs `core.approval.request.read`."""
    return await _approvals.cancel(uow, id, body.reason)
