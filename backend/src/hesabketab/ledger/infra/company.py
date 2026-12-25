"""آنچه دفتر کل از شرکت می‌خواند، پیکربندی دفتر کل شرکت و قفل‌های کارِ چندنفره روی دادهٔ پایه."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from enum import StrEnum
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, SmallInteger, Text, Uuid, func, select, update

from hesabketab.kernel.db.fn import DbFn, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.infra.arrays import array_rows
from hesabketab.ledger.infra.tables_master import COMPANY_CONFIG

__all__ = [
    "CompanyLock",
    "base_currency_of",
    "config_of",
    "lock_company",
    "minor_unit_of",
    "minor_units_of",
    "write_config",
]

COMPANY_BASE_CURRENCY = DbFn("ledger.company_base_currency", {"p_company_id": Uuid()}, returns=str)
CURRENCY_MINOR_UNIT = DbFn("ledger.currency_minor_unit", {"p_currency": Text()}, returns=int)
_C = COMPANY_CONFIG.c
_ASKED = array_rows("asked", currency=Text())
_MINOR_UNITS = select(_ASKED.c.currency, func.ledger.currency_minor_unit(_ASKED.c.currency, type_=SmallInteger()))


class CompanyLock(StrEnum):
    """کارهایی که در یک شرکت یکی‌یکی انجام می‌شوند. کسی که دو قفل می‌خواهد به همین ترتیب می‌گیرد تا بن‌بست نشود."""

    CALENDAR = "calendar"  # سال و دوره
    CHART = "chart"  # سطح، حساب، قالب
    MAPPING = "mapping"  # قاعدهٔ نگاشت، و هر تغییری که مقصد قاعده را بی‌کار می‌کند


async def lock_company(uow: UnitOfWork, company_id: UUID, *locks: CompanyLock) -> None:
    """تا پایان تراکنش. فقط نوشتن دادهٔ پایه پشت آن می‌ماند؛ ثبت سند و خواندن نه."""
    for lock in (item for item in CompanyLock if item in locks):
        key = f"ledger.{lock}:{uow.tenant_id}:{company_id}"
        await uow.session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))


async def base_currency_of(uow: UnitOfWork, company_id: UUID) -> str | None:
    """ارز پایهٔ کنونی شرکت؛ None یعنی این کسب‌وکار چنین شرکتی ندارد."""
    found: str | None = await call_one(uow, COMPANY_BASE_CURRENCY, p_company_id=company_id)
    return found


async def minor_unit_of(uow: UnitOfWork, currency: str) -> int | None:
    """رقم اعشار ارز؛ None یعنی ارز ناشناخته یا غیرفعال است."""
    found: int | None = await call_one(uow, CURRENCY_MINOR_UNIT, p_currency=currency)
    return found


async def minor_units_of(uow: UnitOfWork, currencies: Collection[str]) -> dict[str, int | None]:
    """رقم اعشار چند ارز در یک پرسش؛ ارز ناشناخته یا غیرفعال هم کلیدش هست، با None."""
    if not currencies:
        return {}
    found = await uow.session.execute(_MINOR_UNITS, {"currency": sorted(currencies)})
    return {row[0]: row[1] for row in found}


async def config_of(uow: UnitOfWork, company_id: UUID) -> RowMapping | None:
    stmt = select(COMPANY_CONFIG).where(_C.company_id == company_id)
    return (await uow.session.execute(stmt)).mappings().one_or_none()


async def write_config(uow: UnitOfWork, company_id: UUID, values: Mapping[str, Any]) -> RowMapping:
    """تغییر درونی، پشت قفل شرکت؛ درخواست کاربر با `If-Match` از `update_versioned` می‌رود."""
    stmt = update(COMPANY_CONFIG).where(_C.company_id == company_id).values(**values).returning(COMPANY_CONFIG)
    return (await uow.session.execute(stmt)).mappings().one()
