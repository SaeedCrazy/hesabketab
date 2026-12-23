"""فراخوانی توابع SQL طراحی از راه رجیستری نوع‌دار (برنامهٔ فاز ۱ §۱.۴).

هر تابع یک `DbFn` در `infra` ماژول خودش است و با نام پارامتر (`p_x => :p_x`) صدا زده می‌شود. پارامتری که اعلام نشده مقدار
پیش‌فرض SQL خود را می‌گیرد. `tests/integration/test_db_fn_registry.py` هر `DbFn` را با `pg_proc` می‌سنجد (نام، نوع آرگومان،
ستون‌های نتیجه) و تکیه بر پیش‌فرض `current_date` را رد می‌کند: تاریخ کاری تهران است، نه تاریخ سرور.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from functools import cached_property
from types import NoneType
from typing import Any, cast
from uuid import UUID

from sqlalchemy import TextClause, bindparam, text
from sqlalchemy.types import TypeEngine

from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["DbFn", "call", "call_many", "call_one"]

_NAME_RE = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")
_PARAM_RE = re.compile(r"[a-z][a-z0-9_]*")
_SCALARS = (str, int, bool, bytes, Decimal, UUID, date, datetime, dict, list, NoneType)


@dataclass(frozen=True)
class DbFn[R]:
    """`returns`: نوع ساده (UUID، int، Decimal، …)، `NoneType` برای void، یا dataclass با همان ستون‌های نتیجه."""

    name: str
    params: Mapping[str, TypeEngine[Any]]
    returns: type[R]
    many: bool = False

    def __post_init__(self) -> None:
        if not _NAME_RE.fullmatch(self.name) or not all(_PARAM_RE.fullmatch(p) for p in self.params):
            raise ValueError(f"invalid SQL function declaration {self.name!r}")
        if not self.is_row and self.returns not in _SCALARS:
            raise TypeError(f"{self.name}: returns must be a scalar type or a dataclass")

    @property
    def is_row(self) -> bool:
        return is_dataclass(self.returns)

    @cached_property
    def statement(self) -> TextClause:
        # نام تابع و پارامترها با الگوی بالا سنجیده شده‌اند؛ مقدارها همیشه bind هستند
        arguments = ", ".join(f"{p} => :{p}" for p in self.params)
        source = f"{self.name}({arguments})"
        sql = f"SELECT * FROM {source}" if self.is_row or self.many else f"SELECT {source}"  # noqa: S608
        return text(sql).bindparams(*(bindparam(p, type_=t) for p, t in self.params.items()))


async def call[R](uow: UnitOfWork, fn: DbFn[R], /, **params: object) -> R | list[R]:
    """فهرست برای `many=True` و وگرنه دقیقاً یک نتیجه. نسخه‌های `call_one` و `call_many` نوع دقیق دارند."""
    if set(params) != set(fn.params):
        raise TypeError(f"{fn.name} takes exactly {sorted(fn.params)}, got {sorted(params)}")
    result = await uow.session.execute(fn.statement, params)
    if fn.is_row:
        build = cast("type[Any]", fn.returns)
        rows = [cast("R", build(**row)) for row in result.mappings()]
    else:
        rows = [cast("R", row[0]) for row in result]
    if fn.many:
        return rows
    if len(rows) != 1:
        raise LookupError(f"{fn.name} returned {len(rows)} rows, expected exactly one")
    return rows[0]


async def call_one[R](uow: UnitOfWork, fn: DbFn[R], /, **params: object) -> R:
    if fn.many:
        raise TypeError(f"{fn.name} returns many rows; use call_many")
    return cast("R", await call(uow, fn, **params))


async def call_many[R](uow: UnitOfWork, fn: DbFn[R], /, **params: object) -> list[R]:
    if not fn.many:
        raise TypeError(f"{fn.name} returns one row; use call_one")
    return cast("list[R]", await call(uow, fn, **params))
