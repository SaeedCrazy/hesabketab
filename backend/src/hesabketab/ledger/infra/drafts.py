"""نوشتن پیش‌نویس سند. پیش‌نویس دفتر نیست: عوض و پاک می‌شود و هیچ تریگر تغییرناپذیری ندارد."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import ARRAY, RowMapping, Text, Uuid, and_, any_, bindparam, delete, func, insert, or_, select, update

from hesabketab.kernel.db.fn import DbFn, call_many
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.infra.arrays import array_rows
from hesabketab.ledger.infra.tables_master import ACCOUNT, DIMENSION_TYPE, DIMENSION_VALUE
from hesabketab.ledger.infra.tables_posting import JOURNAL_DRAFT, JOURNAL_DRAFT_LINE

__all__ = ["CodeRepository", "DraftRepository"]


@dataclass(frozen=True, slots=True)
class BranchCode:
    code: str
    id: UUID


BRANCHES_BY_CODE = DbFn(
    "ledger.branches_by_code", {"p_company_id": Uuid(), "p_codes": ARRAY(Text)}, returns=BranchCode, many=True
)

_D, _L = JOURNAL_DRAFT.c, JOURNAL_DRAFT_LINE.c
_A, _DT, _DV = ACCOUNT.c, DIMENSION_TYPE.c, DIMENSION_VALUE.c
_BATCH = 500  # بیش از ۲۰ ستون برای هر سطر؛ سقف پروتکل ۶۵٬۵۳۵ پارامتر است


class DraftRepository:
    async def get(self, uow: UnitOfWork, draft_id: UUID, *, lock: bool = False) -> RowMapping | None:
        stmt = select(JOURNAL_DRAFT).where(_D.id == draft_id)
        if lock:
            stmt = stmt.with_for_update()
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def hold(self, uow: UnitOfWork, draft_id: UUID) -> str | None:
        """وضعیت پیش‌نویسی که تا پایان تراکنش عوض نمی‌شود؛ اگر کسی همین حالا آن را عوض می‌کند، خطای قفل بی انتظار."""
        found: str | None = await uow.session.scalar(
            select(_D.status).where(_D.id == draft_id).with_for_update(read=True, nowait=True)
        )
        return found

    async def insert(self, uow: UnitOfWork, rows: Sequence[Mapping[str, Any]]) -> None:
        for start in range(0, len(rows), _BATCH):
            batch = [{"tenant_id": uow.tenant_id, **row} for row in rows[start : start + _BATCH]]
            await uow.session.execute(insert(JOURNAL_DRAFT).values(batch))

    async def insert_lines(self, uow: UnitOfWork, rows: Sequence[Mapping[str, Any]]) -> None:
        for start in range(0, len(rows), _BATCH):
            batch = [{"tenant_id": uow.tenant_id, **row} for row in rows[start : start + _BATCH]]
            await uow.session.execute(insert(JOURNAL_DRAFT_LINE).values(batch))

    async def clear_lines(self, uow: UnitOfWork, draft_id: UUID) -> None:
        await uow.session.execute(delete(JOURNAL_DRAFT_LINE).where(_L.draft_id == draft_id))

    async def set(self, uow: UnitOfWork, draft_id: UUID, values: Mapping[str, Any]) -> RowMapping:
        """پشت قفل ردیف؛ نسخه را تریگر بالا می‌برد."""
        stmt = update(JOURNAL_DRAFT).where(_D.id == draft_id).values(**values).returning(JOURNAL_DRAFT)
        return (await uow.session.execute(stmt)).mappings().one()

    async def delete(self, uow: UnitOfWork, draft_id: UUID) -> None:
        await uow.session.execute(delete(JOURNAL_DRAFT).where(_D.id == draft_id))


class CodeRepository:
    """کدهایی که کاربر در فایل می‌نویسد ← رکورد همان شرکت. فهرست کدها یک پارامتر آرایه است، نه یک پارامتر برای هر کد."""

    async def accounts(self, uow: UnitOfWork, company_id: UUID, codes: Collection[str]) -> dict[str, RowMapping]:
        stmt = select(_A.id, _A.code, _A.kind, _A.is_active, _A.posting_policy, _A.allowed_source_modules).where(
            _A.company_id == company_id, _A.code == any_(bindparam("p_codes", type_=ARRAY(Text)))
        )
        found = await uow.session.execute(stmt, {"p_codes": sorted(codes)})
        return {row["code"]: row for row in found.mappings()}

    async def branches(self, uow: UnitOfWork, company_id: UUID, codes: Collection[str]) -> dict[str, UUID]:
        found = await call_many(uow, BRANCHES_BY_CODE, p_company_id=company_id, p_codes=sorted(codes))
        return {row.code: row.id for row in found}

    async def dimension_names(self, uow: UnitOfWork) -> dict[str, str]:
        stmt = select(_DT.code, _DT.name).where(_DT.is_active)
        return {row.code: row.name for row in await uow.session.execute(stmt)}

    async def dimension_values(
        self, uow: UnitOfWork, company_id: UUID, keys: Collection[tuple[str, str]]
    ) -> dict[tuple[str, str], RowMapping]:
        """(کد نوع، کد مقدار) ← مقدار مؤثر؛ مقداری که ادغام شده برنده‌اش را می‌دهد."""
        effective = DIMENSION_VALUE.alias("effective")
        asked = array_rows("asked", type_code=Text(), code=Text())
        stmt = (
            select(
                _DT.code.label("type_code"),
                _DV.code,
                effective.c.id,
                effective.c.slot,
                effective.c.is_group,
                effective.c.is_active,
            )
            .select_from(
                asked.join(DIMENSION_TYPE, _DT.code == asked.c.type_code)
                .join(DIMENSION_VALUE, and_(_DV.dimension_type_id == _DT.id, _DV.code == asked.c.code))
                .join(effective, effective.c.id == func.coalesce(_DV.merged_into_id, _DV.id))
            )
            .where(or_(_DV.company_id.is_(None), _DV.company_id == company_id))
        )
        kinds, codes = zip(*sorted(keys), strict=True)
        found = await uow.session.execute(stmt, {"type_code": list(kinds), "code": list(codes)})
        return {(row["type_code"], row["code"]): row for row in found.mappings()}
