"""دسترسی به نوع‌ها و مقدارهای بُعد (تفصیلی)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, Select, func, insert, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as upsert

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.ledger.infra.tables_master import ACCOUNT_DIMENSION_RULE, DIMENSION_TYPE, DIMENSION_VALUE

__all__ = ["DimensionRepository"]

_T = DIMENSION_TYPE.c
_V = DIMENSION_VALUE.c


class DimensionRepository:
    # ------------------------------------------------------------ نوع

    def types(self) -> Select[Any]:
        return select(DIMENSION_TYPE)

    async def type(self, uow: UnitOfWork, type_id: UUID, *, lock: bool = False) -> RowMapping | None:
        """`lock` پشت کسی می‌ماند که همین نوع را در قاعدهٔ حسابی می‌گذارد (`types_by_code`)؛ ثبت سند نه."""
        stmt = self.types().where(_T.id == type_id)
        if lock:
            stmt = stmt.with_for_update(key_share=True)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def type_by_code(self, uow: UnitOfWork, code: str) -> RowMapping | None:
        return (await uow.session.execute(self.types().where(_T.code == code))).mappings().one_or_none()

    async def types_by_code(
        self, uow: UnitOfWork, codes: Collection[str], *, lock: bool = False
    ) -> dict[str, RowMapping]:
        """با `lock` تا پایان تراکنش کسی این نوع‌ها را خاموش نمی‌کند."""
        stmt = self.types().where(_T.code.in_(codes)).order_by(_T.id)
        if lock:
            stmt = stmt.with_for_update(read=True)
        return {row["code"]: row for row in (await uow.session.execute(stmt)).mappings()}

    async def types_of_slot(self, uow: UnitOfWork, slot: int, *, lock: bool = False) -> dict[str, RowMapping]:
        stmt = self.types().where(_T.slot == slot, _T.is_active).order_by(_T.id)
        if lock:
            stmt = stmt.with_for_update(read=True)
        return {row["code"]: row for row in (await uow.session.execute(stmt)).mappings()}

    async def insert_type(self, uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping:
        stmt = insert(DIMENSION_TYPE).values(tenant_id=uow.tenant_id, **values).returning(DIMENSION_TYPE)
        return (await uow.session.execute(stmt)).mappings().one()

    async def update_type(
        self, uow: UnitOfWork, type_id: UUID, values: Mapping[str, Any], expected_version: int
    ) -> RowMapping:
        return await update_versioned(uow, DIMENSION_TYPE, id=type_id, expected_version=expected_version, values=values)

    async def accounts_requiring(self, uow: UnitOfWork, type_id: UUID) -> int:
        """چند حساب این نوع را اجباری کرده‌اند."""
        rule = ACCOUNT_DIMENSION_RULE.c
        stmt = select(func.count()).select_from(ACCOUNT_DIMENSION_RULE)
        found = await uow.session.scalar(stmt.where(rule.dimension_type_id == type_id, rule.requirement == "required"))
        return int(found or 0)

    # ------------------------------------------------------------ مقدار

    def values(self, type_id: UUID) -> Select[Any]:
        return select(DIMENSION_VALUE).where(_V.dimension_type_id == type_id)

    async def value(self, uow: UnitOfWork, value_id: UUID) -> RowMapping | None:
        stmt = select(DIMENSION_VALUE).where(_V.id == value_id)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def lock_values(self, uow: UnitOfWork, *value_ids: UUID) -> dict[UUID, RowMapping]:
        """ردیف‌ها به ترتیب شناسه قفل می‌شوند؛ دو ادغام هم‌زمان با هم بن‌بست نمی‌سازند."""
        stmt = select(DIMENSION_VALUE).where(_V.id.in_(value_ids)).order_by(_V.id).with_for_update(key_share=True)
        return {row["id"]: row for row in (await uow.session.execute(stmt)).mappings()}

    async def of_entity(self, uow: UnitOfWork, type_id: UUID, source_module: str, entity_id: UUID) -> RowMapping | None:
        stmt = self.values(type_id).where(_V.source_module == source_module, _V.source_entity_id == entity_id)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def insert_value(self, uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping:
        stmt = insert(DIMENSION_VALUE).values(tenant_id=uow.tenant_id, **values).returning(DIMENSION_VALUE)
        return (await uow.session.execute(stmt)).mappings().one()

    async def insert_entity_value(self, uow: UnitOfWork, values: Mapping[str, Any]) -> None:
        """مقدار یک رکورد ماژول دیگر. اگر هم‌زمان کس دیگری همین را ساخته، کاری نمی‌کند؛ خواندن بعدی آن را می‌یابد."""
        stmt = upsert(DIMENSION_VALUE).values(tenant_id=uow.tenant_id, **values)
        await uow.session.execute(
            stmt.on_conflict_do_nothing(
                index_elements=["tenant_id", "dimension_type_id", "source_entity_id"],
                index_where=text("source_entity_id IS NOT NULL"),
            )
        )

    async def update_value(
        self, uow: UnitOfWork, value_id: UUID, values: Mapping[str, Any], expected_version: int
    ) -> RowMapping:
        return await update_versioned(
            uow, DIMENSION_VALUE, id=value_id, expected_version=expected_version, values=values
        )

    async def set_value(self, uow: UnitOfWork, value_id: UUID, values: Mapping[str, Any]) -> None:
        await uow.session.execute(update(DIMENSION_VALUE).where(_V.id == value_id).values(**values))

    async def merge(self, uow: UnitOfWork, loser_id: UUID, winner_id: UUID) -> None:
        """بازنده و سپس هرچه پیش‌تر در آن ادغام شده بود به برنده اشاره می‌کنند.

        دو دستور، چون تریگر جابه‌جایی یک اشاره‌گر را فقط وقتی می‌پذیرد که مقصد قبلی‌اش خودش به برنده رسیده باشد.
        """
        change = update(DIMENSION_VALUE).values(merged_into_id=winner_id, is_active=False)
        await uow.session.execute(change.where(_V.id == loser_id))
        await uow.session.execute(change.where(_V.merged_into_id == loser_id))

    async def adopt_children(self, uow: UnitOfWork, loser_id: UUID, winner_id: UUID) -> None:
        await uow.session.execute(update(DIMENSION_VALUE).where(_V.parent_id == loser_id).values(parent_id=winner_id))

    async def lock_tree(self, uow: UnitOfWork, *type_ids: UUID) -> None:
        """تغییر مقدارهای یک نوع یکی‌یکی انجام می‌شود: والد، ادغام، خاموش کردن، و قاعدهٔ نگاشتی که پیش‌فرضش می‌گذارد.

        وگرنه دو جابه‌جایی هم‌زمان با هم حلقه می‌ساختند، یا قاعده‌ای مقداری را می‌گرفت که همان لحظه خاموش می‌شد.
        """
        for type_id in sorted(set(type_ids)):  # ترتیب ثابت: دو نفر با چند نوع بن‌بست نمی‌سازند
            key = f"ledger.dimension_tree:{uow.tenant_id}:{type_id}"
            await uow.session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))

    async def is_below(self, uow: UnitOfWork, value_id: UUID, ancestor_id: UUID) -> bool:
        """آیا `ancestor_id` خود این مقدار یا یکی از والدهای آن است؟ عمق درخت محدود نیست."""
        start = select(_V.id, _V.parent_id).where(_V.id == value_id).cte("chain", recursive=True)
        # UNION، نه UNION ALL: ردیف تکراری دوباره دنبال نمی‌شود، پس پرسش روی حلقه هم پایان می‌یابد
        above = start.union(
            select(_V.id, _V.parent_id).select_from(DIMENSION_VALUE.join(start, _V.id == start.c.parent_id))
        )
        stmt = select(func.count()).select_from(above).where(above.c.id == ancestor_id)
        return bool(await uow.session.scalar(stmt))

    async def active_children(self, uow: UnitOfWork, value_id: UUID) -> int:
        stmt = select(func.count()).select_from(DIMENSION_VALUE).where(_V.parent_id == value_id, _V.is_active)
        return int(await uow.session.scalar(stmt) or 0)

    async def existing(
        self, uow: UnitOfWork, type_id: UUID, value_ids: Collection[UUID], company_id: UUID
    ) -> set[UUID]:
        """کدام‌یک مقداری از این نوع است که سند این شرکت می‌تواند بگیرد؟ گروه و مقدار ادغام‌شده در هیچ سندی نمی‌نشیند."""
        stmt = select(_V.id).where(
            _V.dimension_type_id == type_id,
            _V.id.in_(value_ids),
            _V.is_group.is_(False),
            _V.merged_into_id.is_(None),
            or_(_V.company_id.is_(None), _V.company_id == company_id),
        )
        return set((await uow.session.execute(stmt)).scalars())
