"""پاکت یکتای فهرست‌ها: `{"data": [...], "page": {...}}` (۰۱ §۵-۹؛ برنامهٔ فاز ۱ §۴.۱ ردیف ۸)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from hesabketab.contracts.dto import Dto

__all__ = ["TOTAL_CAP", "Page", "PageInfo", "Total"]

TOTAL_CAP = 10_000


class Total(Dto):
    """شمارش سقف‌دار: `gte` یعنی دست‌کم این تعداد هست و شمارش همان‌جا ایستاده است."""

    value: int
    relation: Literal["eq", "gte"]


class PageInfo(Dto):
    next_cursor: str | None = None
    has_more: bool
    limit: int
    # فقط وقتی `include_total=true` خواسته شده باشد در پاسخ هست
    total: Total | None = Field(default=None, exclude_if=lambda value: value is None)


class Page[T](Dto):
    data: list[T]
    page: PageInfo
