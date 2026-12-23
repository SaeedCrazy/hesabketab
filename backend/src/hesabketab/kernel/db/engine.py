"""ساخت engine با psycopg 3 (D-05، ۰۱ §۵-۵-ب؛ پیکربندی PgBouncer و prepared statement: ADR 0001).

اتصال‌ها با `async_creator`/`creator` از DSN خام libpq ساخته می‌شوند تا هر شکل DSN (URI یا key=value) و
گزینه‌های psycopg (`prepare_threshold`) بی‌تبدیل به URL SQLAlchemy کار کنند. هیچ `SET` سطح نشستی فرستاده نمی‌شود؛
context مستأجر فقط با `set_config(…, true)` در UnitOfWork فاز ۱ تنظیم می‌شود. `hide_parameters=True` در هر engine
مقدار پارامترهای SQL (نام، شماره کارت، توکن) را از متن استثنا و لاگ SQLAlchemy بیرون نگه می‌دارد (INV-SEC-02).
"""

from __future__ import annotations

from typing import Any

import psycopg
from sqlalchemy import Engine, create_engine
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from hesabketab.kernel.settings import Settings

__all__ = ["async_engine", "migrate_engine", "runtime_engine"]


def async_engine(
    dsn: str,
    *,
    prepare_threshold: int | None,
    pool_size: int,
    application_name: str,
) -> AsyncEngine:
    async def connect() -> psycopg.AsyncConnection[Any]:
        return await psycopg.AsyncConnection.connect(
            dsn, prepare_threshold=prepare_threshold, application_name=application_name
        )

    return create_async_engine(
        "postgresql+psycopg://",
        async_creator=connect,
        pool_size=pool_size,
        max_overflow=0,
        hide_parameters=True,
        pool_pre_ping=True,  # ۰۱ §۸ سناریوی ۲: اتصال شکسته پس از failover دور انداخته می‌شود
    )


def runtime_engine(settings: Settings) -> AsyncEngine:
    """engine زمان اجرا برای صفحهٔ همین فرایند (`hk_app` در صفحهٔ داده، `hk_platform_app` در صفحهٔ کنترل)."""
    db = settings.database
    return async_engine(
        settings.runtime_dsn(),
        prepare_threshold=db.prepare_threshold,
        pool_size=db.pool_size,
        application_name=f"hk-{settings.role}",
    )


def migrate_engine(dsn: str) -> Engine:
    """engine همگام migrate: اتصال مستقیم، بی‌استخر و بی‌prepared statement (اسکریپت‌های چنددستوری)."""

    def connect() -> psycopg.Connection[Any]:
        return psycopg.connect(dsn, prepare_threshold=None, application_name="hk-migrate")

    return create_engine("postgresql+psycopg://", creator=connect, poolclass=NullPool, hide_parameters=True)
