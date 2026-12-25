"""مسیرهای دورهٔ نگهداری، توقیف قانونی و درخواست دادهٔ شخصی (۰۲ §۶)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, status
from pydantic import AwareDatetime

from hesabketab.core.api.retention import (
    DataCopyOut,
    DataDecisionIn,
    DataExecutionIn,
    DataRequestIn,
    DataRequestOut,
    DataSubjectService,
    LegalHoldIn,
    LegalHoldOut,
    LegalHoldService,
    RetentionClassesOut,
    RetentionClassOut,
    RetentionOverrideIn,
    RetentionPolicyService,
)
from hesabketab.core.domain.retention import HoldScope, RequestStatus, RequestType, SubjectType
from hesabketab.core.http.settings import VersionBefore
from hesabketab.core.infra.tables_retention import DATA_REQUEST, LEGAL_HOLD
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_periods, _holds, _requests = RetentionPolicyService(), LegalHoldService(), DataSubjectService()
_PERIOD, _HOLD, _REQUEST = "core.retention.manage", "core.legal_hold.manage", "core.data_request.manage"
_H, _R = LEGAL_HOLD.c, DATA_REQUEST.c

ClassCode = Annotated[str, Path(pattern=r"^[a-z][a-z0-9_]{1,60}$")]
HOLDS = KeysetQuery(
    SortSpec({"placed_at": _H.placed_at}, id=_H.id, default="-placed_at"),
    FilterSpec(
        {
            "scope": choice(_H.scope, HoldScope),
            "company_id": choice(_H.company_id, UUID),
            "subject_id": choice(_H.subject_id, UUID),
            "released_at": ranged(_H.released_at, AwareDatetime),
        }
    ),
)
REQUESTS = KeysetQuery(
    SortSpec({"received_at": _R.received_at}, id=_R.id, default="-received_at"),
    FilterSpec(
        {
            "status": choice(_R.status, RequestStatus),
            "request_type": choice(_R.request_type, RequestType),
            "subject_type": choice(_R.subject_type, SubjectType),
            "subject_id": choice(_R.subject_id, UUID),
        }
    ),
)


@router.get("/core/retention-overrides", operation_id="core_retention_list")
@hk_route(permission=_PERIOD, tx=TxMode.READ)
async def list_periods(uow: Uow) -> RetentionClassesOut:
    """How long each kind of data is kept, with the limits of each kind and the choice of this business."""
    return await _periods.classes(uow)


@router.put("/core/retention-overrides/{class_code}", operation_id="core_retention_update")
@hk_route(permission=_PERIOD, tx=TxMode.WRITE)
async def set_period(
    uow: Uow, class_code: ClassCode, body: RetentionOverrideIn, expected_version: VersionBefore
) -> RetentionClassOut:
    """Set how many days this kind of data is kept. A shorter period deletes older data in the next nightly run.
    Periods that come from the law cannot be set."""
    return await _periods.set(uow, class_code, body, expected_version)


@router.get("/core/legal-holds", operation_id="core_legal_hold_list")
@hk_route(permission=_HOLD, tx=TxMode.READ)
async def list_holds(uow: Uow, req: Annotated[ListRequest, Depends(HOLDS.request)]) -> Page[LegalHoldOut]:
    """Legal holds, released ones included."""
    return await HOLDS.page(uow, _holds.listing(uow), req, LegalHoldOut.from_row)


@router.post("/core/legal-holds", operation_id="core_legal_hold_place", status_code=status.HTTP_201_CREATED)
@hk_route(permission=_HOLD, tx=TxMode.WRITE)
async def place_hold(uow: Uow, body: LegalHoldIn) -> LegalHoldOut:
    """Stop the deletion of data from now on. A hold on the business or on a company stops every deletion."""
    return await _holds.place(uow, body)


@router.post("/core/legal-holds/{id}/release", operation_id="core_legal_hold_release")
@hk_route(permission=_HOLD, tx=TxMode.WRITE)
async def release_hold(uow: Uow, id: UUID) -> LegalHoldOut:
    """End a hold. It cannot be placed again; make a new one."""
    return await _holds.release(uow, id)


@router.get("/core/data-subject-requests", operation_id="core_data_request_list")
@hk_route(permission=_REQUEST, tx=TxMode.READ)
async def list_requests(uow: Uow, req: Annotated[ListRequest, Depends(REQUESTS.request)]) -> Page[DataRequestOut]:
    """Requests about the personal data of one person."""
    return await REQUESTS.page(uow, _requests.listing(uow), req, DataRequestOut.from_row)


@router.post(
    "/core/data-subject-requests", operation_id="core_data_request_create", status_code=status.HTTP_201_CREATED
)
@hk_route(permission=_REQUEST, tx=TxMode.WRITE)
async def receive_request(uow: Uow, body: DataRequestIn) -> DataRequestOut:
    """Enter a request to see, take out, erase or correct the personal data of one person."""
    return await _requests.receive(uow, body)


@router.get("/core/data-subject-requests/{id}", operation_id="core_data_request_get")
@hk_route(permission=_REQUEST, tx=TxMode.READ)
async def get_request(uow: Uow, id: UUID) -> DataRequestOut:
    """One request with its plan and result."""
    return await _requests.get(uow, id)


@router.post("/core/data-subject-requests/{id}/approve", operation_id="core_data_request_approve")
@hk_route(permission=_REQUEST, tx=TxMode.WRITE)
async def approve_request(uow: Uow, id: UUID, body: DataDecisionIn) -> DataRequestOut:
    """Approve. Another person than the one who entered it must do this. The plan shows what will be erased and what
    must stay."""
    return await _requests.approve(uow, id, body)


@router.post("/core/data-subject-requests/{id}/reject", operation_id="core_data_request_reject")
@hk_route(permission=_REQUEST, tx=TxMode.WRITE)
async def reject_request(uow: Uow, id: UUID, body: DataDecisionIn) -> DataRequestOut:
    """Reject. This is final."""
    return await _requests.reject(uow, id, body)


@router.post("/core/data-subject-requests/{id}/execute", operation_id="core_data_request_execute")
@hk_route(permission=_REQUEST, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def execute_request(uow: Uow, id: UUID, body: DataExecutionIn) -> DataRequestOut:
    """Carry out an approved request. An erasure cannot be undone, and a legal hold stops it."""
    return await _requests.execute(uow, id, body)


# POST است، چون هر بار خواندن ردیف ممیزی دارد؛ پاسخ دادهٔ شخصی است، پس هرگز برای بازپخش نگه داشته نمی‌شود
@router.post("/core/data-subject-requests/{id}/data", operation_id="core_data_request_read")
@hk_route(permission=_REQUEST, tx=TxMode.WRITE, idempotency=Idem.NONE)
async def read_data(uow: Uow, id: UUID) -> DataCopyOut:
    """The data itself, to give to the person. It is available for 30 days after an access or export request is carried
    out, and each reading is recorded."""
    return await _requests.read(uow, id)
