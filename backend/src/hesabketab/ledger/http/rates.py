"""مسیرهای نوع نرخ و نرخ ارز (۰۳ §۶). نرخ‌ها مال همهٔ شرکت‌های کسب‌وکارند."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status

from hesabketab.contracts.dto import IsoDate
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route
from hesabketab.ledger.api.access import FX_MANAGE, permit
from hesabketab.ledger.api.rates import (
    ExchangeRateIn,
    ExchangeRateOut,
    FxRateService,
    RateImportIn,
    RateImportOut,
    RateTypeIn,
    RateTypeOut,
    RateTypePatch,
)
from hesabketab.ledger.infra.rates import RateRepository
from hesabketab.ledger.infra.tables_master import EXCHANGE_RATE, RATE_TYPE

__all__ = ["router"]

router = APIRouter(tags=["ledger"])
_service = FxRateService()
_rates = RateRepository()
_T, _X = RATE_TYPE.c, EXCHANGE_RATE.c

TYPES = KeysetQuery(
    SortSpec({"code": _T.code}, id=_T.id, default="code"), FilterSpec({"is_active": choice(_T.is_active, bool)})
)
RATES = KeysetQuery(
    SortSpec({"rate_date": _X.rate_date, "currency": _X.currency}, id=_X.id, default="-rate_date,currency"),
    FilterSpec(
        {
            "rate_type_id": choice(_X.rate_type_id, UUID),
            "currency": choice(_X.currency, str),
            "base_currency": choice(_X.base_currency, str),
            "rate_date": ranged(_X.rate_date, IsoDate),
        }
    ),
)


@router.get("/ledger/rate-types", operation_id="ledger_rate_type_list")
@hk_route(permission=FX_MANAGE, tx=TxMode.READ)
async def list_types(uow: Uow, req: Annotated[ListRequest, Depends(TYPES.request)]) -> Page[RateTypeOut]:
    """Kinds of exchange rate, such as NIMA or free market."""
    return await TYPES.page(uow, _rates.types(), req, RateTypeOut.from_row)


@router.post("/ledger/rate-types", operation_id="ledger_rate_type_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission=FX_MANAGE, tx=TxMode.WRITE)
async def create_type(uow: Uow, body: RateTypeIn) -> RateTypeOut:
    """Add a kind of exchange rate."""
    await permit(uow, FX_MANAGE, None)
    return await _service.create_type(uow, body)


@router.patch("/ledger/rate-types/{id}", operation_id="ledger_rate_type_update")
@hk_route(permission=FX_MANAGE, tx=TxMode.WRITE)
async def update_type(uow: Uow, id: UUID, body: RateTypePatch, expected_version: IfMatch) -> RateTypeOut:
    """Change the name, the default or how old a rate may be before it counts as missing."""
    await permit(uow, FX_MANAGE, None)
    return await _service.update_type(uow, id, body, expected_version)


@router.get("/ledger/exchange-rates", operation_id="ledger_exchange_rate_list")
@hk_route(permission=FX_MANAGE, tx=TxMode.READ)
async def list_rates(uow: Uow, req: Annotated[ListRequest, Depends(RATES.request)]) -> Page[ExchangeRateOut]:
    """Exchange rates, the newest first."""
    return await RATES.page(uow, _rates.rates(), req, ExchangeRateOut.from_row)


@router.post("/ledger/exchange-rates", operation_id="ledger_exchange_rate_set")
@hk_route(permission=FX_MANAGE, tx=TxMode.WRITE)
async def set_rate(uow: Uow, body: ExchangeRateIn) -> ExchangeRateOut:
    """Record the rate of a day. A rate of the same day is replaced; posted journals keep the rate they used."""
    await permit(uow, FX_MANAGE, None)
    return await _service.record(uow, body)


@router.post("/ledger/exchange-rates/import", operation_id="ledger_exchange_rate_import")
@hk_route(permission=FX_MANAGE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def import_rates(uow: Uow, body: RateImportIn) -> RateImportOut:
    """Record many rates at once, all or none. Wrong rows come back with their position."""
    await permit(uow, FX_MANAGE, None)
    return await _service.import_rates(uow, body)
