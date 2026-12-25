"""مسیرهای سال و دورهٔ مالی، قفل ماژولی و درخواست بازکردن قفل (۰۳ §۶)."""

from __future__ import annotations

from typing import Annotated, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response, status

from hesabketab.contracts.dto import IsoDate
from hesabketab.core.api import ScopeColumns, ScopedQuery
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route
from hesabketab.ledger.api.access import (
    FISCAL_MANAGE,
    FISCAL_READ,
    PERIOD_CLOSE,
    PERIOD_LOCK,
    PERIOD_UNLOCK,
    permit,
)
from hesabketab.ledger.api.calendar import (
    FiscalCalendarService,
    FiscalPeriodOut,
    FiscalYearIn,
    FiscalYearOut,
    FiscalYearPatch,
    FiscalYearQuery,
    FiscalYearSummary,
    ModuleLockIn,
    ModuleLockOut,
    PeriodEventOut,
    PeriodStatusIn,
    UnlockRequestIn,
    UnlockRequestOut,
)
from hesabketab.ledger.domain.calendar import PeriodPlan
from hesabketab.ledger.domain.fields import ModuleName, Reason
from hesabketab.ledger.infra.calendar import CalendarRepository
from hesabketab.ledger.infra.company import CompanyLock
from hesabketab.ledger.infra.tables_master import FISCAL_YEAR, PERIOD_STATUS_EVENT

__all__ = ["router"]

router = APIRouter(tags=["ledger"])
_service = FiscalCalendarService()
_lookup = FiscalYearQuery()
_calendar = CalendarRepository()
_Y, _E = FISCAL_YEAR.c, PERIOD_STATUS_EVENT.c
_IN_SCOPE: Final = ScopedQuery(FISCAL_READ, ScopeColumns(company_id=_Y.company_id))

YEARS = KeysetQuery(
    SortSpec({"start_date": _Y.start_date, "code": _Y.code}, id=_Y.id, default="-start_date"),
    FilterSpec(
        {
            "code": choice(_Y.code, str),
            "status": choice(_Y.status, str),
            "start_date": ranged(_Y.start_date, IsoDate),
            "end_date": ranged(_Y.end_date, IsoDate),
        }
    ),
)
HISTORY = KeysetQuery(SortSpec({"occurred_at": _E.occurred_at}, id=_E.id, default="-occurred_at"))


async def _permit_year(uow: Uow, permission: str, fiscal_year_id: UUID, *locks: CompanyLock) -> None:
    await permit(uow, permission, (await _service.get_year(uow, fiscal_year_id)).company_id, *locks)


async def _permit_period(uow: Uow, permission: str, period_id: UUID, *locks: CompanyLock) -> None:
    await permit(uow, permission, (await _service.get_period(uow, period_id)).company_id, *locks)


@router.get("/ledger/companies/{id}/fiscal-years", operation_id="ledger_fiscal_year_list")
@hk_route(permission=FISCAL_READ, tx=TxMode.READ)
async def list_years(
    uow: Uow, id: UUID, req: Annotated[ListRequest, Depends(YEARS.request)]
) -> Page[FiscalYearSummary]:
    """Fiscal years of a company, the newest first."""
    stmt = await _IN_SCOPE.apply(uow, _calendar.years(id))
    await permit(uow, FISCAL_READ, id)
    return await YEARS.page(uow, stmt, req, FiscalYearSummary.from_row)


@router.post(
    "/ledger/companies/{id}/fiscal-years",
    operation_id="ledger_fiscal_year_create",
    status_code=status.HTTP_201_CREATED,
)
@hk_route(permission=FISCAL_MANAGE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def create_year(uow: Uow, id: UUID, body: FiscalYearIn, response: Response) -> FiscalYearOut:
    """Add the next fiscal year with all its periods. It starts the day after the previous year ends."""
    await permit(uow, FISCAL_MANAGE, id, CompanyLock.CALENDAR)
    custom = None
    if body.periods is not None:
        custom = [PeriodPlan(p.name, p.start_date, p.end_date) for p in body.periods]
    year_id = await _service.create_year(
        uow,
        id,
        code=body.code,
        start=body.start_date,
        end=body.end_date,
        scheme=body.scheme,
        custom_periods=custom,
        name=body.name,
    )
    response.headers["Location"] = f"/api/v1/ledger/fiscal-years/{year_id}"
    return await _service.get_year(uow, year_id)


@router.get("/ledger/fiscal-years/for-date", operation_id="ledger_fiscal_year_for_date")
@hk_route(permission=FISCAL_READ, tx=TxMode.READ)
async def year_for_date(
    uow: Uow, company_id: Annotated[UUID, Query()], date: Annotated[IsoDate, Query()]
) -> FiscalYearOut:
    """The fiscal year that contains a business date."""
    await permit(uow, FISCAL_READ, company_id)
    found = await _lookup.for_date(uow, company_id, date)
    if found is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    return await _service.get_year(uow, found.id)


@router.get("/ledger/fiscal-years/{id}", operation_id="ledger_fiscal_year_get")
@hk_route(permission=FISCAL_READ, tx=TxMode.READ)
async def get_year(uow: Uow, id: UUID) -> FiscalYearOut:
    """One fiscal year with its periods and their module locks."""
    await _permit_year(uow, FISCAL_READ, id)
    return await _service.get_year(uow, id)


@router.patch("/ledger/fiscal-years/{id}", operation_id="ledger_fiscal_year_update")
@hk_route(permission=FISCAL_MANAGE, tx=TxMode.WRITE)
async def update_year(uow: Uow, id: UUID, body: FiscalYearPatch, expected_version: IfMatch) -> FiscalYearOut:
    """Record the tracking code of the official books of this year."""
    await _permit_year(uow, FISCAL_MANAGE, id, CompanyLock.CALENDAR)
    await _service.set_books_registration_code(uow, id, body.books_registration_code, row_version=expected_version)
    return await _service.get_year(uow, id)


@router.get("/ledger/fiscal-periods/{id}", operation_id="ledger_fiscal_period_get")
@hk_route(permission=FISCAL_READ, tx=TxMode.READ)
async def get_period(uow: Uow, id: UUID) -> FiscalPeriodOut:
    """One period with its module locks."""
    await _permit_period(uow, FISCAL_READ, id)
    return await _service.get_period(uow, id)


@router.get("/ledger/fiscal-periods/{id}/history", operation_id="ledger_fiscal_period_history")
@hk_route(permission=FISCAL_READ, tx=TxMode.READ)
async def period_history(
    uow: Uow, id: UUID, req: Annotated[ListRequest, Depends(HISTORY.request)]
) -> Page[PeriodEventOut]:
    """Every status change of a period with its reason, the newest first."""
    await _permit_period(uow, FISCAL_READ, id)
    return await HISTORY.page(uow, _calendar.history(id), req, PeriodEventOut.from_row)


@router.post("/ledger/fiscal-periods/{id}/status", operation_id="ledger_fiscal_period_status_set")
@hk_route(permission=FISCAL_READ, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def set_period_status(uow: Uow, id: UUID, body: PeriodStatusIn) -> FiscalPeriodOut:
    """Close, reopen, lock or unlock a period.

    Closing needs `ledger.period.close`, reopening `ledger.period.reopen`, locking `ledger.period.lock` and unlocking
    `ledger.period.unlock` with an approved request. Postings in progress finish first; later ones see the new status.
    """
    # اول قفل: کسی که پشت تغییر دیگری مانده مجوز گذاری را می‌خواهد که پس از انتظار رخ می‌دهد، نه آنچه پیش از آن بود
    await _permit_period(uow, FISCAL_READ, id, CompanyLock.CALENDAR)
    step = await _service.requirement(uow, id, body.to)
    await _permit_period(uow, step.permission, id)
    if body.override_blockers:
        await _permit_period(uow, PERIOD_CLOSE, id)
    await _service.set_period_status(
        uow,
        id,
        body.to,
        reason=body.reason,
        approval_request_id=body.approval_request_id,
        override_blockers=body.override_blockers,
    )
    return await _service.get_period(uow, id)


@router.post(
    "/ledger/fiscal-periods/{id}/unlock-requests",
    operation_id="ledger_fiscal_period_unlock_request",
    status_code=status.HTTP_201_CREATED,
)
@hk_route(permission=PERIOD_UNLOCK, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def request_unlock(uow: Uow, id: UUID, body: UnlockRequestIn) -> UnlockRequestOut:
    """Ask for the approval that unlocking needs. Approving does not unlock by itself."""
    await _permit_period(uow, PERIOD_UNLOCK, id, CompanyLock.CALENDAR)
    request_id = await _service.request_unlock(uow, id, body.reason)
    return UnlockRequestOut(period_id=id, approval_request_id=request_id)


@router.put("/ledger/fiscal-periods/{id}/module-locks/{module}", operation_id="ledger_period_module_lock_set")
@hk_route(permission=PERIOD_LOCK, tx=TxMode.WRITE)
async def lock_module(uow: Uow, id: UUID, module: Annotated[ModuleName, Path()], body: ModuleLockIn) -> ModuleLockOut:
    """Stop the postings of one module in a period, for example after its tax return is sent.

    A module that is already locked keeps its first reason.
    """
    await _permit_period(uow, PERIOD_LOCK, id, CompanyLock.CALENDAR)
    if body.override_blockers:
        await _permit_period(uow, PERIOD_CLOSE, id)
    await _service.lock_module(uow, id, module, body.reason, override_blockers=body.override_blockers)
    return next(lock for lock in (await _service.get_period(uow, id)).module_locks if lock.module == module)


@router.delete(
    "/ledger/fiscal-periods/{id}/module-locks/{module}",
    operation_id="ledger_period_module_lock_delete",
    status_code=status.HTTP_204_NO_CONTENT,
)
@hk_route(permission=PERIOD_LOCK, tx=TxMode.WRITE)
async def unlock_module(
    uow: Uow, id: UUID, module: Annotated[ModuleName, Path()], reason: Annotated[Reason, Query()]
) -> None:
    """Allow the module to post in this period again."""
    await _permit_period(uow, PERIOD_LOCK, id, CompanyLock.CALENDAR)
    await _service.unlock_module(uow, id, module, reason)
