"""پیش‌نیازهای دفتر کل که صفحهٔ راه‌اندازی و عملیات دیگر می‌پرسند (D3-7؛ ۰۲ §۵.۲۱). همه فقط می‌خوانند."""

from __future__ import annotations

from uuid import UUID

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.api.access import today
from hesabketab.ledger.infra.accounts import AccountRepository
from hesabketab.ledger.infra.calendar import CalendarRepository
from hesabketab.ledger.infra.mapping import MappingRepository

__all__ = ["chart_ready", "fiscal_year_ready", "mapping_ready"]

_chart = AccountRepository()
_calendar = CalendarRepository()
_mapping = MappingRepository()


async def chart_ready(uow: UnitOfWork, company_id: UUID) -> bool:
    """شرکت کدینگ دارد."""
    return await _chart.has_any(uow, company_id)


async def fiscal_year_ready(uow: UnitOfWork, company_id: UUID) -> bool:
    """امروز تهران در یک سال مالی باز است؛ شب عید بی سال تازه، فردا هیچ سندی ثبت نمی‌شود."""
    year = await _calendar.year_of_date(uow, company_id, today())
    return year is not None and year["status"] == "open"


async def mapping_ready(uow: UnitOfWork, company_id: UUID) -> bool:
    """همهٔ کلیدهای لازم و کلیدهای ماژول‌های روشن حساب پیش‌فرض دارند (D-L30)."""
    return not await _mapping.gaps(uow, company_id, await _mapping.reference_date(uow, company_id, today()))
