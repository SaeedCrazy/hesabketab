"""توابع SQL صف و رویداد که با نقش `hk_dispatcher` صدا زده می‌شوند (برنامهٔ فاز ۱ §۱.۴).

`kernel.db.fn.call` یک `UnitOfWork` می‌خواهد، ولی برداشتن و درو پیش از شناختن مستأجر و روی اتصال خود زمان اجرا هستند؛
`on_connection` همان فراخوانی با نام پارامتر است. `core.job_claim` و `core.schedule_due` این‌جا نیستند، چون ردیف کامل
جدول را می‌دهند و `DbFn` همهٔ ستون‌های نتیجه را می‌خواهد: مهاجرتی که ستونی به `core.job` می‌افزاید کارگر نسخهٔ پیشین را
می‌شکست. آن دو ستون‌های خود را نام می‌برند.
"""

from __future__ import annotations

from typing import cast
from uuid import UUID

from sqlalchemy import Boolean, DateTime, Integer, Text, Uuid
from sqlalchemy.ext.asyncio import AsyncConnection

from hesabketab.kernel.db.fn import DbFn

__all__ = ["EXECUTOR_ALLOWED", "PURGE_EPHEMERAL", "REAP_EXPIRED", "SCHEDULE_FIRE", "on_connection"]

REAP_EXPIRED = DbFn("core.job_reap_expired", {"p_limit": Integer()}, int)
EXECUTOR_ALLOWED = DbFn("core.tenant_executor_allowed", {"p_kind": Text(), "p_name": Text(), "p_status": Text()}, bool)
SCHEDULE_FIRE = DbFn(
    "core.schedule_fire",
    {
        "p_schedule_id": Uuid(),
        "p_fire_at": DateTime(timezone=True),
        "p_next_fire_at": DateTime(timezone=True),
        "p_fire": Boolean(),
    },
    UUID,  # NULL: همین نوبت پیش‌تر کار خود را ساخته یا نوبت فقط رد شده است
)
PURGE_EPHEMERAL = DbFn("core.purge_ephemeral", {"p_limit": Integer()}, dict)


async def on_connection[R](conn: AsyncConnection, fn: DbFn[R], /, **params: object) -> R | None:
    """تابع تک‌مقدار روی اتصال `hk_dispatcher`."""
    if fn.many or fn.is_row:
        raise TypeError(f"{fn.name} returns rows")
    if set(params) != set(fn.params):
        raise TypeError(f"{fn.name} takes exactly {sorted(fn.params)}, got {sorted(params)}")
    return cast("R | None", await conn.scalar(fn.statement, params))
