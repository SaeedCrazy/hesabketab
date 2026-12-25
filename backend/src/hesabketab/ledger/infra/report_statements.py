"""صورت‌های مالی از روی قالب‌های نسخه‌دار: مقدار ردیف‌ها، حساب‌های هر ردیف و نگاشت صریح شرکت (۰۳ §۵-۱۱)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Boolean, Date, Integer, RowMapping, Text, Uuid, and_, delete, insert, select
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import TypeEngine

from hesabketab.kernel.db.fn import DbFn, call_many
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.infra.balances import among
from hesabketab.ledger.infra.statements import STATEMENTS
from hesabketab.ledger.infra.tables_master import ACCOUNT
from hesabketab.ledger.infra.tables_reporting import ROW_MAP, TEMPLATE, TEMPLATE_ROW

__all__ = ["CoverageProblem", "ReportStatementRepository"]

_T, _R, _M, _A = TEMPLATE.c, TEMPLATE_ROW.c, ROW_MAP.c, ACCOUNT.c


@dataclass(frozen=True, slots=True)
class StatementValue:
    row_code: str
    sort_order: int
    label_fa: str
    value: Decimal | None
    is_check_row: bool


@dataclass(frozen=True, slots=True)
class RowAccount:
    row_code: str
    account_id: UUID


@dataclass(frozen=True, slots=True)
class CoverageProblem:
    account_id: UUID
    code: str
    problem: str
    row_codes: list[str] | None


_TEMPLATE: Final[Mapping[str, TypeEngine[Any]]] = {
    "p_company_id": Uuid(),
    "p_template_code": Text(),
    "p_version": Integer(),
}
EVALUATE_STATEMENT = DbFn(
    "ledger.evaluate_statement",
    {**_TEMPLATE, "p_from": Date(), "p_to": Date(), "p_include_closing": Boolean()},
    returns=StatementValue,
    many=True,
)
REPORT_ROW_ACCOUNTS = DbFn("ledger.report_row_accounts", _TEMPLATE, returns=RowAccount, many=True)
REPORT_COVERAGE = DbFn(
    "ledger.report_coverage",
    {"p_company_id": Uuid(), "p_templates": ARRAY(Text()), "p_versions": ARRAY(Integer())},
    returns=CoverageProblem,
    many=True,
)


class ReportStatementRepository:
    async def template(self, uow: UnitOfWork, code: str, version: int | None) -> RowMapping | None:
        """نسخهٔ خواسته‌شده یا آخرین نسخهٔ منتشرشده. نسخهٔ بازنشسته هم خواندنی است تا گزارش سال‌های پیش عوض نشود."""
        stmt = select(TEMPLATE).where(_T.code == code, _T.status != "draft")
        if version is None:
            stmt = stmt.where(_T.status == "published").order_by(_T.version.desc()).limit(1)
        else:
            stmt = stmt.where(_T.version == version)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def templates(self, uow: UnitOfWork) -> list[RowMapping]:
        """آخرین نسخهٔ منتشرشدهٔ هر قالب."""
        stmt = select(TEMPLATE).distinct(_T.code).where(_T.status == "published").order_by(_T.code, _T.version.desc())
        return list((await uow.session.execute(stmt)).mappings())

    async def rows(self, uow: UnitOfWork, code: str, version: int) -> list[RowMapping]:
        stmt = select(TEMPLATE_ROW).where(_R.template_code == code, _R.template_version == version)
        return list((await uow.session.execute(stmt.order_by(_R.sort_order))).mappings())

    async def values(
        self, uow: UnitOfWork, company_id: UUID, code: str, version: int, since: date, to: date, closing: bool
    ) -> dict[str, Decimal | None]:
        found = await call_many(
            uow,
            EVALUATE_STATEMENT,
            p_company_id=company_id,
            p_template_code=code,
            p_version=version,
            p_from=since,
            p_to=to,
            p_include_closing=closing,
        )
        return {row.row_code: row.value for row in found}

    async def row_accounts(self, uow: UnitOfWork, company_id: UUID, code: str, version: int) -> dict[str, list[UUID]]:
        found: dict[str, list[UUID]] = {}
        for row in await call_many(
            uow, REPORT_ROW_ACCOUNTS, p_company_id=company_id, p_template_code=code, p_version=version
        ):
            found.setdefault(row.row_code, []).append(row.account_id)
        return found

    async def coverage(
        self, uow: UnitOfWork, company_id: UUID, versions: Mapping[str, int] | None = None
    ) -> list[CoverageProblem]:
        """حساب‌هایی که در ترازنامه و سود و زیان جایی ندارند یا بیش از یک جا دارند.

        `versions` نسخهٔ یک قالب را عوض می‌کند.
        """
        latest = {row["code"]: row["version"] for row in await self.templates(uow) if row["code"] in STATEMENTS}
        asked = latest | {code: v for code, v in (versions or {}).items() if code in STATEMENTS}
        found = await call_many(
            uow,
            REPORT_COVERAGE,
            p_company_id=company_id,
            p_templates=list(asked),
            p_versions=list(asked.values()),
        )
        return sorted(found, key=lambda item: item.code)

    # ------------------------------------------------------------ نگاشت صریح

    async def placements(self, uow: UnitOfWork, company_id: UUID, code: str, version: int) -> list[RowMapping]:
        stmt = (
            select(_M.account_id, _A.code.label("account_code"), _A.name.label("account_name"), _M.row_code)
            .select_from(ROW_MAP.join(ACCOUNT, and_(_A.tenant_id == _M.tenant_id, _A.id == _M.account_id)))
            .where(_M.company_id == company_id, _M.template_code == code, _M.template_version == version)
            .order_by(_A.code)
        )
        return list((await uow.session.execute(stmt)).mappings())

    async def accounts_of(self, uow: UnitOfWork, company_id: UUID, ids: Collection[UUID]) -> dict[UUID, RowMapping]:
        stmt = select(_A.id, _A.kind, _A.account_type).where(_A.company_id == company_id, _A.id == among(ids))
        return {row["id"]: row for row in (await uow.session.execute(stmt)).mappings()}

    async def replace_placements(
        self, uow: UnitOfWork, company_id: UUID, code: str, version: int, rows: Sequence[tuple[UUID, str]]
    ) -> None:
        """همهٔ جاهای این قالب با `rows` عوض می‌شود؛ قالب‌های دیگر دست نمی‌خورند."""
        mine = (_M.company_id == company_id, _M.template_code == code, _M.template_version == version)
        await uow.session.execute(delete(ROW_MAP).where(*mine))
        if rows:
            await uow.session.execute(
                insert(ROW_MAP),
                [
                    {
                        "tenant_id": uow.tenant_id,
                        "company_id": company_id,
                        "template_code": code,
                        "template_version": version,
                        "account_id": account_id,
                        "row_code": row_code,
                    }
                    for account_id, row_code in rows
                ],
            )
