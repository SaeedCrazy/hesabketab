"""ابزار آزمون شماره‌گذاری: سری، دستگاه، سال مالی جلالی و خواندن دفتر شماره."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any
from uuid import UUID, uuid5

from tests.support.database import Database
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.core.api.numbering import Allocation, NumberingService, ResetPolicy, SeriesScope, SeriesSpec
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.ports import FiscalYearRef
from hesabketab.kernel.time.jalali import to_jalali, year_bounds

INVOICE = "test.sales_invoice"
NOWRUZ_1405 = date(2026, 3, 21)  # ۱ فروردین ۱۴۰۵
SPACE = UUID("0f000000-0000-7000-8000-000000000001")


@dataclass
class JalaliFiscalYears:
    """`FiscalYearLookup` آزمون: سال مالی = سال جلالی، جز سال‌هایی که در `missing` است."""

    missing: set[int] = field(default_factory=set)

    async def for_date(self, uow: UnitOfWork, company_id: UUID, d: date) -> FiscalYearRef | None:
        year = to_jalali(d)[0]
        if year in self.missing:
            return None
        start, end = year_bounds(year)
        return FiscalYearRef(
            uuid5(SPACE, f"{company_id}:{year}"), company_id, str(year), f"سال {year}", start, end, "IRR"
        )

    def key(self, company_id: UUID, year: int) -> str:
        return f"fy:{uuid5(SPACE, f'{company_id}:{year}')}"


def series_spec(tenant: SeedTenant, **values: Any) -> SeriesSpec:
    base: dict[str, Any] = {
        "company_id": tenant.company_id,
        "code": "invoice",
        "name": "فاکتور فروش",
        "doc_type": INVOICE,
        "pattern": "{jy}-{seq:4}",
        "reset_policy": ResetPolicy.JALALI_YEAR,
    }
    return SeriesSpec(**(base | values))


def device_spec(tenant: SeedTenant, device_id: UUID, code: str = "K1", **values: Any) -> SeriesSpec:
    base: dict[str, Any] = {
        "code": f"pos-{code.lower()}",
        "scope": SeriesScope.DEVICE,
        "allocation": Allocation.DEVICE,
        "branch_id": tenant.branch_id,
        "device_id": device_id,
        "device_code": code,
        "pattern": "{device}-{jy}-{seq}",
    }
    return series_spec(tenant, **(base | values))


async def ensure(tenant: SeedTenant, spec: SeriesSpec) -> UUID:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        return await NumberingService().ensure_series(uow, spec)


def add_device(db: Database, tenant: SeedTenant, name: str = "صندوق", *, status: str = "active", **values: Any) -> UUID:
    device_id = uuid7()
    place = {"company_id": tenant.company_id, "branch_id": tenant.branch_id} | values
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.device (tenant_id, id, company_id, branch_id, kind, name, public_key, status,"
            " registered_by, activated_at, revoked_at, revoke_reason)"
            " VALUES (%(tenant)s, %(id)s, %(company_id)s, %(branch_id)s, 'pos', %(name)s, sha256(%(key)s), %(status)s,"
            "         %(owner)s, now(), CASE WHEN %(status)s = 'active' THEN NULL ELSE now() END,"
            "         CASE WHEN %(status)s = 'active' THEN NULL ELSE 'گم شد' END)",
            place | {"tenant": tenant.id, "id": device_id, "name": name, "key": device_id.bytes, "status": status,
                     "owner": tenant.owner.user_id},
        )  # fmt: skip
    return device_id


def add_branch(db: Database, tenant: SeedTenant, code: str = "B2") -> UUID:
    branch_id = uuid7()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.branch (tenant_id, id, company_id, code, name) VALUES (%s, %s, %s, %s, 'شعبهٔ دیگر')",
            (tenant.id, branch_id, tenant.company_id, code),
        )
    return branch_id


def issued(db: Database, series_id: UUID, period_key: str | None = None) -> list[dict[str, Any]]:
    """دفتر شماره‌های یک سری به ترتیب عدد."""
    sql = (
        "SELECT * FROM core.number_issued WHERE series_id = %s AND (%s::text IS NULL OR period_key = %s)"
        " ORDER BY period_key, value"
    )
    return rows(db, sql, series_id, period_key, period_key)


def counters(db: Database, series_id: UUID) -> dict[str, int]:
    found = rows(db, "SELECT period_key, next_value FROM core.number_counter WHERE series_id = %s", series_id)
    return {row["period_key"]: row["next_value"] for row in found}
