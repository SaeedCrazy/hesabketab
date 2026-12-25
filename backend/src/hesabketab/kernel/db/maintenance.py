"""تراکنش نگهداری با `hk_migrator`: درون‌ریزی `.hkx` و بررسی آن (R-IMPORT؛ ۰۲ §۵.۱۵).

این نقش RLS را دور می‌زند و `session_replication_role = replica` تریگرها و کلیدهای خارجی را خاموش می‌کند. پس هیچ نگهبان
پایگاه داده‌ای در این تراکنش کار نمی‌کند و درستی را خود فراخوان پیش از COMMIT ثابت می‌کند (`core.import_verify`).
API و worker این اتصال را ندارند؛ فقط فرمان `hk hkx` در پنجرهٔ نگهداری آن را می‌سازد.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from hesabketab.kernel.db.engine import async_engine
from hesabketab.kernel.db.guc import GUC_OPTION, UOW_TOKEN

__all__ = ["MAINTENANCE", "replica_transaction"]

MAINTENANCE = "hk_maintenance"  # نشان همین اتصال در execution options

_LOCK_TIMEOUT = "5s"
_ENTER = text("""
  SELECT set_config('app.tenant_id', :tenant_id, true),
         set_config('app.request_id', :request_id, true),
         set_config('lock_timeout', :lock_timeout, true),
         set_config('session_replication_role', 'replica', true)""").execution_options(**{GUC_OPTION: UOW_TOKEN})


@asynccontextmanager
async def replica_transaction(dsn: str, *, tenant_id: UUID, request_id: str) -> AsyncIterator[AsyncConnection]:
    """یک تراکنش روی اتصال مستقیم migrate در زمینهٔ یک مستأجر. خروج عادی COMMIT و هر استثنا ROLLBACK است."""
    engine = async_engine(dsn, prepare_threshold=None, pool_size=1, application_name="hk-maintenance")
    try:
        async with engine.execution_options(**{MAINTENANCE: True}).begin() as conn:
            await conn.execute(
                _ENTER, {"tenant_id": str(tenant_id), "request_id": request_id, "lock_timeout": _LOCK_TIMEOUT}
            )
            yield conn
    finally:
        await engine.dispose()
