"""وضعیت تازهٔ مستأجر برای کار، تحویل و زمان‌بند.

`core.tenant` و `core.event_subscriber` جدول ماژول core‌اند و هسته آن‌ها را مستقیم نمی‌خواند؛ core این درگاه را پیاده
می‌کند. خواندن روی اتصال `hk_dispatcher` است، چون پیش از شناختن وضعیت هیچ تراکنشی با زمینهٔ مستأجر باز نمی‌شود.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncConnection

from hesabketab.kernel.context import TenantRef
from hesabketab.kernel.ports import Port, declare_port

__all__ = ["TenantDirectory", "tenant_directory"]


class TenantDirectory(Protocol):
    async def find(self, conn: AsyncConnection, tenant_id: UUID, *, cell_id: str) -> TenantRef | None:
        """مستأجر با وضعیت همین لحظه، نه نمای مسیریابی ۳۰ ثانیه‌ای."""
        ...

    async def delivery_limits(self, conn: AsyncConnection) -> Mapping[str, int]:
        """سقف تلاش هر مشترک رویداد (`core.event_subscriber.max_attempts`)."""
        ...


tenant_directory: Port[TenantDirectory] = declare_port("tenant_directory")
