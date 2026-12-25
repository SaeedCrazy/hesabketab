"""فهرست بلند شناسه و کد در پرسش: یک پارامتر آرایه برای هر ستون، نه یک پارامتر برای هر مقدار.

پروتکل PostgreSQL بیش از ۶۵٬۵۳۵ پارامتر نمی‌پذیرد و سند بزرگ یا فایل ورودی به آن می‌رسد. درخت پرسش و نقشهٔ اجرای آن هم
با شمار مقدارها عوض نمی‌شود.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import bindparam, column, func
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.types import TypeEngine

__all__ = ["array_rows"]


def array_rows(alias: str, **columns: TypeEngine[Any]) -> Any:
    """`unnest` چند آرایهٔ هم‌طول به شکل جدول. نام هر پارامتر همان نام ستون است."""
    arrays = [bindparam(name, type_=ARRAY(kind)) for name, kind in columns.items()]
    return (
        func.unnest(*arrays).table_valued(*(column(name, kind) for name, kind in columns.items())).render_derived(alias)
    )
