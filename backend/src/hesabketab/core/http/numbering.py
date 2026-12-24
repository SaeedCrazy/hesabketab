"""مسیرهای شماره‌گذاری (۰۲ §۷): سری‌ها، پیش‌نمایش، کسری، رزرو بازه برای دستگاه و ابطال شمارهٔ گم‌شده."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response, status

from hesabketab.core.api.numbering import (
    Allocation,
    BusinessDate,
    NumberGapsOut,
    PeriodKey,
    ReservationCloseIn,
    ReservationCloseOut,
    ReservationIn,
    ReservationOut,
    SeriesIn,
    SeriesOut,
    SeriesPatch,
    SeriesPreviewOut,
    SeriesScope,
    SeriesService,
    SeriesVoidIn,
    SeriesVoidOut,
)
from hesabketab.core.infra.tables_numbering import NUMBER_SERIES
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_series = SeriesService()
_S = NUMBER_SERIES.c

SERIES = KeysetQuery(
    SortSpec({"code": _S.code, "created_at": _S.created_at}, id=_S.id, default="code"),
    FilterSpec(
        {
            "company_id": choice(_S.company_id, UUID),
            "branch_id": choice(_S.branch_id, UUID, nullable=True),
            "device_id": choice(_S.device_id, UUID, nullable=True),
            "doc_type": choice(_S.doc_type, str),
            "scope": choice(_S.scope, SeriesScope),
            "allocation": choice(_S.allocation, Allocation),
            "is_default": choice(_S.is_default, bool),
            "is_active": choice(_S.is_active, bool),
        }
    ),
)


@router.get("/core/number-series", operation_id="core_number_series_list")
@hk_route(permission="core.numbering.read", tx=TxMode.READ)
async def list_series(uow: Uow, req: Annotated[ListRequest, Depends(SERIES.request)]) -> Page[SeriesOut]:
    """Number series of the companies and branches in your scope."""
    return await SERIES.page(uow, await _series.list_series(uow), req, SeriesOut.from_row)


@router.post("/core/number-series", operation_id="core_number_series_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission="core.numbering.manage", tx=TxMode.WRITE)
async def create_series(uow: Uow, body: SeriesIn, response: Response) -> SeriesOut:
    """Create a series. A new default series replaces the current default of the same document and place."""
    created = await _series.create(uow, body)
    response.headers["Location"] = f"/api/v1/core/number-series/{created.id}"
    return created


@router.get("/core/number-series/{id}", operation_id="core_number_series_get")
@hk_route(permission="core.numbering.read", tx=TxMode.READ)
async def get_series(uow: Uow, id: UUID) -> SeriesOut:
    """One number series."""
    return await _series.get(uow, id)


@router.patch("/core/number-series/{id}", operation_id="core_number_series_update")
@hk_route(permission="core.numbering.manage", tx=TxMode.WRITE)
async def update_series(uow: Uow, id: UUID, body: SeriesPatch, expected_version: IfMatch) -> SeriesOut:
    """Change a series. Its reset policy and start value are fixed once it has issued a number."""
    return await _series.update(uow, id, body, expected_version)


@router.get("/core/number-series/{id}/preview", operation_id="core_number_series_preview")
@hk_route(permission="core.numbering.read", tx=TxMode.READ)
async def preview_number(uow: Uow, id: UUID, date: Annotated[BusinessDate, Query()]) -> SeriesPreviewOut:
    """The number the next document of this date would get. Nothing is reserved."""
    return await _series.preview(uow, id, date)


@router.get("/core/number-series/{id}/gaps", operation_id="core_number_series_gaps")
@hk_route(permission="core.numbering.read", tx=TxMode.READ)
async def list_gaps(uow: Uow, id: UUID, period: Annotated[PeriodKey, Query()]) -> NumberGapsOut:
    """Numbers of a period that are neither used, voided nor reserved. A server series never has any."""
    return await _series.gaps(uow, id, period)


@router.post(
    "/core/number-series/{id}/reservations",
    operation_id="core_number_reservation_create",
    status_code=status.HTTP_201_CREATED,
)
@hk_route(permission="core.numbering.reserve", tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def reserve_range(uow: Uow, id: UUID, body: ReservationIn) -> ReservationOut:
    """Give one device a continuous range that it can use while it is offline."""
    return await _series.reserve(uow, id, body)


@router.post("/core/number-reservations/{id}/close", operation_id="core_number_reservation_close")
@hk_route(permission="core.numbering.reserve", tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def close_reservation(uow: Uow, id: UUID, body: ReservationCloseIn) -> ReservationCloseOut:
    """Close a range for good. Its unused numbers are voided with this reason."""
    return await _series.close_reservation(uow, id, body)


@router.post(
    "/core/number-series/{id}/voids", operation_id="core_number_void_create", status_code=status.HTTP_201_CREATED
)
@hk_route(permission="core.numbering.void", tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def void_numbers(uow: Uow, id: UUID, body: SeriesVoidIn) -> SeriesVoidOut:
    """Account for numbers a device lost. A number of a server series can never be voided."""
    return await _series.void(uow, id, body)
