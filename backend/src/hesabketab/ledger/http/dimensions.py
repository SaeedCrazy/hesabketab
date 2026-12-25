"""مسیرهای نوع و مقدار بُعد (۰۳ §۶)."""

from __future__ import annotations

from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import or_, select

from hesabketab.core.api import ScopeColumns, ScopedQuery
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, searchable
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route
from hesabketab.ledger.api.access import DIMENSION_MANAGE, DIMENSION_READ, permit
from hesabketab.ledger.api.dimensions import (
    DimensionMergeIn,
    DimensionService,
    DimensionTypeIn,
    DimensionTypeOut,
    DimensionTypePatch,
    DimensionValueCreate,
    DimensionValueIn,
    DimensionValueOut,
    DimensionValuePatch,
)
from hesabketab.ledger.infra.dimensions import DimensionRepository
from hesabketab.ledger.infra.tables_master import DIMENSION_TYPE, DIMENSION_VALUE

__all__ = ["router"]

router = APIRouter(tags=["ledger"])
_service = DimensionService()
_dimensions = DimensionRepository()
_T, _V = DIMENSION_TYPE.c, DIMENSION_VALUE.c
_IN_SCOPE: Final = ScopedQuery(DIMENSION_READ, ScopeColumns(company_id=_V.company_id))

TYPES = KeysetQuery(
    SortSpec({"slot": _T.slot, "code": _T.code, "sort_order": _T.sort_order}, id=_T.id, default="slot,sort_order"),
    FilterSpec(
        {
            "slot": choice(_T.slot, int),
            "owner_module": choice(_T.owner_module, str),
            "is_active": choice(_T.is_active, bool),
        }
    ),
)
VALUES = KeysetQuery(
    SortSpec({"code": _V.code, "name": _V.name}, id=_V.id, default="code"),
    FilterSpec(
        {
            "company_id": choice(_V.company_id, UUID, nullable=True),
            "parent_id": choice(_V.parent_id, UUID, nullable=True),
            "is_group": choice(_V.is_group, bool),
            "is_active": choice(_V.is_active, bool),
            "merged_into_id": choice(_V.merged_into_id, UUID, nullable=True),
            "name": searchable(_V.name_search),
        },
        search=[_V.name_search, _V.code],
    ),
)


async def _permit_value(uow: Uow, value_id: UUID) -> None:
    """مقدار مشترک همهٔ شرکت‌ها را فقط کسی عوض می‌کند که مجوزش محدود به یک شرکت نیست."""
    value = await _service.get_value(uow, value_id)
    if value.company_id is None and not await current_authorizer().holds(uow, DIMENSION_READ, ScopeRef()):
        raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
    await permit(uow, DIMENSION_MANAGE, value.company_id)


@router.get("/ledger/dimension-types", operation_id="ledger_dimension_type_list")
@hk_route(permission=DIMENSION_READ, tx=TxMode.READ)
async def list_types(uow: Uow, req: Annotated[ListRequest, Depends(TYPES.request)]) -> Page[DimensionTypeOut]:
    """Dimension types of the business: party, bank account, cost centre, project and your own types."""
    return await TYPES.page(uow, _dimensions.types(), req, DimensionTypeOut.from_row)


@router.post(
    "/ledger/dimension-types", operation_id="ledger_dimension_type_create", status_code=status.HTTP_201_CREATED
)
@hk_route(permission=DIMENSION_MANAGE, tx=TxMode.WRITE)
async def create_type(uow: Uow, body: DimensionTypeIn, response: Response) -> DimensionTypeOut:
    """Add your own dimension type. Its place in the journal line cannot change later."""
    await permit(uow, DIMENSION_MANAGE, None)
    created = await _service.create_type(uow, body)
    response.headers["Location"] = f"/api/v1/ledger/dimension-types/{created.id}"
    return created


@router.get("/ledger/dimension-types/{id}", operation_id="ledger_dimension_type_get")
@hk_route(permission=DIMENSION_READ, tx=TxMode.READ)
async def get_type(uow: Uow, id: UUID) -> DimensionTypeOut:
    """One dimension type."""
    return await _service.get_type(uow, id)


@router.patch("/ledger/dimension-types/{id}", operation_id="ledger_dimension_type_update")
@hk_route(permission=DIMENSION_MANAGE, tx=TxMode.WRITE)
async def update_type(uow: Uow, id: UUID, body: DimensionTypePatch, expected_version: IfMatch) -> DimensionTypeOut:
    """Rename a type, or switch one of your own types off once no account requires it."""
    await permit(uow, DIMENSION_MANAGE, None)
    return await _service.update_type(uow, id, body, expected_version)


@router.get("/ledger/dimension-types/{type_id}/values", operation_id="ledger_dimension_value_list")
@hk_route(permission=DIMENSION_READ, tx=TxMode.READ)
async def list_values(
    uow: Uow, type_id: UUID, req: Annotated[ListRequest, Depends(VALUES.request)]
) -> Page[DimensionValueOut]:
    """Values of a type that are shared by all companies or belong to a company in your scope."""
    own = await _IN_SCOPE.apply(uow, select(_V.id))
    await _service.get_type(uow, type_id)
    stmt = _dimensions.values(type_id).where(or_(_V.company_id.is_(None), _V.id.in_(own)))
    return await VALUES.page(uow, stmt, req, DimensionValueOut.from_row)


@router.post(
    "/ledger/dimension-types/{type_id}/values",
    operation_id="ledger_dimension_value_create",
    status_code=status.HTTP_201_CREATED,
)
@hk_route(permission=DIMENSION_MANAGE, tx=TxMode.WRITE)
async def create_value(uow: Uow, type_id: UUID, body: DimensionValueIn, response: Response) -> DimensionValueOut:
    """Add a cost centre, a project or a value of your own type."""
    await permit(uow, DIMENSION_MANAGE, body.company_id)
    value_id = await _service.create_value(uow, DimensionValueCreate(type_id=type_id, **body.model_dump()))
    response.headers["Location"] = f"/api/v1/ledger/dimension-values/{value_id}"
    return await _service.get_value(uow, value_id)


@router.get("/ledger/dimension-values/{id}", operation_id="ledger_dimension_value_get")
@hk_route(permission=DIMENSION_READ, tx=TxMode.READ)
async def get_value(uow: Uow, id: UUID) -> DimensionValueOut:
    """One dimension value."""
    value = await _service.get_value(uow, id)
    if value.company_id is not None:
        await permit(uow, DIMENSION_READ, value.company_id)
    return value


@router.patch("/ledger/dimension-values/{id}", operation_id="ledger_dimension_value_update")
@hk_route(permission=DIMENSION_MANAGE, tx=TxMode.WRITE)
async def update_value(uow: Uow, id: UUID, body: DimensionValuePatch, expected_version: IfMatch) -> DimensionValueOut:
    """Change or deactivate a value the ledger itself keeps. Parties and bank accounts change in their own module."""
    await _permit_value(uow, id)
    return await _service.update_value(uow, id, body, expected_version)


@router.post("/ledger/dimension-values/{id}/merge", operation_id="ledger_dimension_value_merge")
@hk_route(permission=DIMENSION_MANAGE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def merge_value(uow: Uow, id: UUID, body: DimensionMergeIn) -> DimensionValueOut:
    """Merge this value into another one. Old journals keep their lines; reports show both as one. Cannot be undone."""
    await _permit_value(uow, id)
    winner = await _service.find_value(uow, body.winner_id)
    if winner is not None and winner.company_id is not None:
        await permit(uow, DIMENSION_MANAGE, winner.company_id)
    return await _service.merge_own(uow, id, body.winner_id)
