"""به‌روزرسانی با هم‌روندی خوش‌بینانه (برنامهٔ فاز ۱ §۱.۷): `row_version` همان `ETag` و `If-Match` است.

نسخه را تریگر `core.touch_row` می‌سازد؛ این‌جا فقط شرط `WHERE id = … AND row_version = …` گذاشته می‌شود. RLS ردیف مستأجر
دیگر را پنهان می‌کند، پس آن هم ۴۰۴ است و وجودش لو نمی‌رود.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, RowMapping, TableClause, select, update

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = ["update_versioned"]


async def update_versioned(
    uow: UnitOfWork,
    table: TableClause,
    *,
    id: UUID,
    expected_version: int | None,
    values: Mapping[str, Any],
    returning: Sequence[ColumnElement[Any]] | None = None,
    not_found: ErrorCode = ErrorCode.RESOURCE_NOT_FOUND,
) -> RowMapping:
    """ردیف تازه را برمی‌گرداند (پیش‌فرض همهٔ ستون‌های اعلام‌شدهٔ `table`).

    بی `expected_version` ← ۴۲۸، نسخهٔ متفاوت ← ۴۱۲، ردیف ناپیدا ← `not_found`.
    """
    if expected_version is None:
        raise ProblemError(ErrorCode.CONCURRENCY_PRECONDITION_REQUIRED)
    if not values:
        raise ValueError("update_versioned needs at least one value")
    columns = tuple(returning) if returning is not None else tuple(table.c)
    result = await uow.session.execute(
        update(table)
        .where(table.c.id == id, table.c.row_version == expected_version)
        .values(dict(values))
        .returning(*columns)
    )
    row = result.mappings().one_or_none()
    if row is not None:
        return row
    exists = await uow.session.scalar(select(table.c.id).where(table.c.id == id))
    raise ProblemError(not_found if exists is None else ErrorCode.CONCURRENCY_STALE)
