"""راه‌اندازی دفتر کل هر کسب‌وکار و هر شرکت (۰۳ §۵-۳؛ INV-LED-50).

هر دو قلاب در همان تراکنشی اجرا می‌شوند که کسب‌وکار یا شرکت ساخته می‌شود: یا شرکت با کدینگ، سال مالی، سری شمارهٔ سند و نگاشت
کامل آماده است یا اصلاً ساخته نشده. اجرای دوبارهٔ هر دو بی‌اثر است.
"""

from __future__ import annotations

from typing import Final

import structlog

from hesabketab.core.api import CompanyInput, NumberingService, ProvisionInput, ResetPolicy, SeriesScope, SeriesSpec
from hesabketab.kernel.db.fn import DbFn, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.time.jalali import to_jalali
from hesabketab.ledger.api.access import today
from hesabketab.ledger.api.accounts import AccountService
from hesabketab.ledger.api.calendar import FiscalCalendarService
from hesabketab.ledger.infra.accounts import AccountRepository
from hesabketab.ledger.infra.calendar import CalendarRepository

__all__ = ["BASE_TEMPLATE", "JOURNAL_SERIES", "provision_company", "provision_tenant"]

BASE_TEMPLATE: Final = ("ir.general", 1)
JOURNAL_SERIES: Final = "ledger.journal"
PROVISION_TENANT = DbFn("ledger.provision_tenant", {}, returns=int)
log = structlog.get_logger(__name__)

_accounts = AccountService()
_calendar = FiscalCalendarService()
_numbering = NumberingService()
_chart = AccountRepository()
_years = CalendarRepository()


async def provision_tenant(uow: UnitOfWork, p: ProvisionInput) -> None:
    """نوع‌های بُعد سامانه (شخص، بانک، مرکز هزینه و …) و نوع نرخ پیش‌فرض."""
    await call_one(uow, PROVISION_TENANT)


async def provision_company(uow: UnitOfWork, company: CompanyInput) -> None:
    """کدینگ پایه و افزونه‌های صنف، نخستین سال مالی با دوره‌های ماهانه و سری شمارهٔ سند.

    سال مالی همان است که سازندهٔ شرکت گفته، وگرنه سال شمسی جاری از تاریخ امروز تهران: شرکتی که شب ۲۹ اسفند پس از
    نیمه‌شب تهران ساخته شود در سال تازه شروع می‌کند، هرچند UTC هنوز سال پیش است.
    """
    company_id = company.company_id
    await call_one(uow, PROVISION_TENANT)  # کسب‌وکاری که پیش از نصب دفتر کل ساخته شده؛ برای بقیه بی‌اثر است
    if not await _chart.has_any(uow, company_id):
        await _accounts.apply_template(uow, company_id, *BASE_TEMPLATE)
    for code, version in await _chart.extensions_of(uow, BASE_TEMPLATE, company.industry_packs):
        await _accounts.apply_extension(uow, company_id, code, version)
    if await _years.last_year(uow, company_id) is None:
        await _create_first_year(uow, company)
    await _numbering.ensure_series(
        uow,
        SeriesSpec(
            company_id=company_id,
            code=JOURNAL_SERIES,
            name="سند حسابداری",
            doc_type=JOURNAL_SERIES,
            pattern="{seq}",
            scope=SeriesScope.COMPANY,
            reset_policy=ResetPolicy.FISCAL_YEAR,
        ),
    )
    log.info("ledger_company_ready", company_id=str(company_id), kind=company.kind)


async def _create_first_year(uow: UnitOfWork, company: CompanyInput) -> None:
    wanted = company.first_fiscal_year
    if wanted is None:
        await _calendar.create_first_year(uow, company.company_id, to_jalali(today()).year)
        return
    first, last = to_jalali(wanted.start_date).year, to_jalali(wanted.end_date).year
    await _calendar.create_year(
        uow,
        company.company_id,
        code=str(first) if first == last else f"{first}-{last}",
        start=wanted.start_date,
        end=wanted.end_date,
        scheme="jalali_month",
    )
