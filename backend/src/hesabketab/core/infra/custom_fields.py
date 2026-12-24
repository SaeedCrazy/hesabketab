"""دسترسی به تعریف‌ها و نمایهٔ فیلد سفارشی."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, Select, func, insert, select

from hesabketab.core.domain.custom_fields import CustomFieldDef, DataType, FieldOption
from hesabketab.core.infra.tables_custom_fields import CUSTOM_FIELD_DEF, CUSTOM_FIELD_ENTITY, PERMISSION_CODE
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned

__all__ = ["CustomFieldRepository", "field_from_row"]

_D = CUSTOM_FIELD_DEF.c


def field_from_row(row: Mapping[Any, Any] | RowMapping) -> CustomFieldDef:
    values = {name: row[name] for name in CustomFieldDef.__dataclass_fields__}
    values["data_type"] = DataType(values["data_type"])
    values["options"] = tuple(FieldOption(**option) for option in values["options"] or ())
    return CustomFieldDef(**values)


class CustomFieldRepository:
    def listing(self) -> Select[Any]:
        return select(CUSTOM_FIELD_DEF)

    async def fields(self, uow: UnitOfWork, entity_type: str) -> tuple[CustomFieldDef, ...]:
        """همهٔ تعریف‌های یک منبع، بازنشسته هم: دادهٔ قدیمی هنوز آن‌ها را دارد."""
        stmt = select(CUSTOM_FIELD_DEF).where(_D.entity_type == entity_type).order_by(_D.position, _D.code)
        return tuple(field_from_row(row) for row in (await uow.session.execute(stmt)).mappings())

    async def row(self, uow: UnitOfWork, field_id: UUID) -> RowMapping | None:
        stmt = select(CUSTOM_FIELD_DEF).where(_D.id == field_id)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def entities(self, uow: UnitOfWork) -> dict[str, int]:
        """منبع‌هایی که فیلد سفارشی دارند ← سقف فیلد فعال."""
        columns = CUSTOM_FIELD_ENTITY.c
        rows = await uow.session.execute(select(columns.entity_type, columns.max_fields))
        return {entity_type: int(maximum) for entity_type, maximum in rows}

    async def count_active(self, uow: UnitOfWork, entity_type: str, *, besides: UUID | None = None) -> int:
        """شمار فیلدهای فعال؛ قفل تا پایان تراکنش، دو ساختن هم‌زمان را پشت هم می‌کند تا هر دو از سقف نگذرند."""
        key = func.hashtextextended(f"core.custom_field:{uow.tenant_id}:{entity_type}", 0)
        await uow.session.execute(select(func.pg_advisory_xact_lock(key)))
        stmt = select(func.count()).where(_D.entity_type == entity_type, _D.status == "active")
        if besides is not None:
            stmt = stmt.where(_D.id != besides)
        return int(await uow.session.scalar(stmt) or 0)

    async def unknown_permissions(self, uow: UnitOfWork, codes: Iterable[str]) -> set[str]:
        wanted = set(codes)
        if not wanted:
            return set()
        known = await uow.session.scalars(select(PERMISSION_CODE.c.code).where(PERMISSION_CODE.c.code.in_(wanted)))
        return wanted - set(known)

    async def insert(self, uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping:
        stmt = insert(CUSTOM_FIELD_DEF).values(tenant_id=uow.tenant_id, **values).returning(*CUSTOM_FIELD_DEF.c)
        return (await uow.session.execute(stmt)).mappings().one()

    async def update(
        self, uow: UnitOfWork, field_id: UUID, values: Mapping[str, Any], expected_version: int
    ) -> RowMapping:
        return await update_versioned(
            uow, CUSTOM_FIELD_DEF, id=field_id, expected_version=expected_version, values=values
        )
