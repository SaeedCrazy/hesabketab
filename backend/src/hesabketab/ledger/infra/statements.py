"""جای هر حساب در صورت وضعیت مالی و سود و زیان. حساب بی‌سرفصل یا دوسرفصلی صورت‌ها را نامتوازن می‌کند (۰۳ §۵-۱۰)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final
from uuid import UUID

from sqlalchemy import Integer, Text, Uuid, and_, func, insert, literal, select

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.domain.accounts import StatementRow
from hesabketab.ledger.infra.tables_master import (
    ACCOUNT,
    REPORT_ACCOUNT_MAP,
    REPORT_TEMPLATE,
    REPORT_TEMPLATE_ROW,
)

__all__ = ["STATEMENTS", "StatementRepository"]

STATEMENTS: Final = ("ir.bs", "ir.pl")
_T, _R, _A = REPORT_TEMPLATE.c, REPORT_TEMPLATE_ROW.c, ACCOUNT.c


class StatementRepository:
    async def rows(self, uow: UnitOfWork) -> list[StatementRow]:
        """سرفصل‌های آخرین نسخهٔ منتشرشدهٔ دو صورت، به ترتیب خود صورت."""
        latest = (
            select(_T.code, func.max(_T.version).label("version"))
            .where(_T.code.in_(STATEMENTS), _T.status == "published")
            .group_by(_T.code)
            .subquery("latest")
        )
        stmt = (
            select(_R.template_code, _R.template_version, _R.row_code, _R.label_fa, _R.selector["tags_any"])
            .join(latest, (latest.c.code == _R.template_code) & (latest.c.version == _R.template_version))
            .where(_R.row_type == "accounts", _R.balance_basis != "opening")
            .order_by(_R.template_code, _R.sort_order)
        )
        return [StatementRow(r[0], r[1], r[2], r[3], tuple(r[4] or ())) for r in await uow.session.execute(stmt)]

    async def rows_of(
        self, uow: UnitOfWork, company_id: UUID, account_id: UUID, rows: Iterable[StatementRow]
    ) -> list[StatementRow]:
        """کدام‌یک از `rows` این حساب را جمع می‌زند؟ همان تابع گزارش؛ نگاشت صریح شرکت بر برچسب حساب مقدم است."""
        found: list[StatementRow] = []
        for template, version in sorted({(row.template, row.version) for row in rows}):
            placed = func.ledger.report_row_accounts(
                literal(company_id, Uuid), literal(template, Text), literal(version, Integer)
            ).table_valued("row_code", "account_id")
            stmt = select(placed.c.row_code).where(placed.c.account_id == account_id)
            codes = set((await uow.session.execute(stmt)).scalars())
            found += [row for row in rows if (row.template, row.version) == (template, version) and row.code in codes]
        return found

    async def tags_below(self, uow: UnitOfWork, parent_id: UUID, nature: str) -> list[list[str]]:
        """برچسب‌های هر حساب ثبتی فعال زیر این والد با این ماهیت."""
        active = (_A.kind == "posting", _A.is_active)
        stmt = select(_A.tags).where(_A.parent_id == parent_id, _A.nature == nature, *active)
        return [list(tags) for tags in (await uow.session.execute(stmt)).scalars()]

    async def copy_map(self, uow: UnitOfWork, source: UUID, target: UUID) -> None:
        """سرفصل‌هایی که شرکت مبدأ برای تک‌تک حساب‌ها تعیین کرده، روی حساب هم‌کد شرکت مقصد."""
        own, twin = REPORT_ACCOUNT_MAP.c, ACCOUNT.alias("twin")
        kept = ("template_code", "template_version", "row_code")
        rows = (
            select(literal(uow.tenant_id, Uuid), literal(target, Uuid), twin.c.id, *(own[name] for name in kept))
            .select_from(
                REPORT_ACCOUNT_MAP.join(ACCOUNT, _A.id == own.account_id).join(
                    twin, and_(twin.c.company_id == target, twin.c.code == _A.code)
                )
            )
            .where(own.company_id == source)
        )
        names = ["tenant_id", "company_id", "account_id", *kept]
        await uow.session.execute(insert(REPORT_ACCOUNT_MAP).from_select(names, rows))
