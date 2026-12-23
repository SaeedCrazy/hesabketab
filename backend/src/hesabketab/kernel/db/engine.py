"""ساخت engine با psycopg 3 و انتخاب engine هر نقش (D-05، ۰۱ §۵-۵؛ PgBouncer و prepared statement: ADR 0001).

اتصال‌ها با `async_creator`/`creator` از DSN خام libpq ساخته می‌شوند تا هر شکل DSN (URI یا key=value) و
گزینه‌های psycopg (`prepare_threshold`) بی‌تبدیل به URL SQLAlchemy کار کنند. هیچ `SET` سطح نشستی فرستاده نمی‌شود و نگهبان
`kernel.db.guc` آن را رد هم می‌کند. `hide_parameters=True` در هر engine مقدار پارامترهای SQL (نام، شماره کارت، توکن) را
از متن استثنا و لاگ SQLAlchemy بیرون نگه می‌دارد (INV-SEC-02).
"""

from __future__ import annotations

import asyncio
from enum import StrEnum
from typing import Any

import psycopg
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.pool import NullPool

from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.guc import reject_foreign_set
from hesabketab.kernel.settings import SecretRef, Settings

__all__ = ["LOCAL_CELL", "DbPurpose", "DbRouter", "async_engine", "migrate_engine", "runtime_engine"]

LOCAL_CELL = "local"  # cell_id نصب‌هایی که سلول ندارند (On-prem، لبه، توسعه)
_POOL_TIMEOUT_S = 5.0
_abandoned: set[asyncio.Task[psycopg.AsyncConnection[Any]]] = set()  # حلقهٔ رویداد به task فقط ارجاع ضعیف دارد


def _guard_statements(
    conn: object, cursor: object, statement: str, parameters: object, context: Any, executemany: bool
) -> None:
    reject_foreign_set(statement, context.execution_options if context is not None else {})


def _close_abandoned(task: asyncio.Task[psycopg.AsyncConnection[Any]]) -> None:
    _abandoned.discard(task)
    if not task.cancelled() and task.exception() is None:
        task.result().pgconn.finish()


async def _connect(dsn: str, options: dict[str, Any]) -> psycopg.AsyncConnection[Any]:
    """اتصال تازه. لغو درخواست وسط ورود به پایگاه داده اتصال نیمه‌باز نمی‌گذارد: ورود در پس‌زمینه تمام و همان‌جا بسته می‌شود.

    بی این کار هر لغو (کلاینتی که می‌رود) یک backend را تا زباله‌روبی پایتون نگه می‌دارد و سقف اتصال‌ها پر می‌شود.
    """
    task = asyncio.ensure_future(psycopg.AsyncConnection.connect(dsn, **options))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        _abandoned.add(task)
        task.add_done_callback(_close_abandoned)
        raise


def async_engine(
    dsn: str,
    *,
    prepare_threshold: int | None,
    pool_size: int,
    application_name: str,
) -> AsyncEngine:
    unready: set[psycopg.AsyncConnection[Any]] = set()

    def close_unready(conn: psycopg.AsyncConnection[Any]) -> None:
        if conn in unready:
            unready.discard(conn)
            conn.pgconn.finish()

    async def connect() -> psycopg.AsyncConnection[Any]:
        conn = await _connect(dsn, {"prepare_threshold": prepare_threshold, "application_name": application_name})
        # SQLAlchemy اتصالی را که درخواستش وسط آماده‌سازی نخست (`first_connect`) لغو شود نه به استخر می‌دهد و نه می‌بندد
        if (task := asyncio.current_task()) is not None:
            unready.add(conn)
            task.add_done_callback(lambda _: close_unready(conn))
        return conn

    engine = create_async_engine(
        "postgresql+psycopg://",
        async_creator=connect,
        pool_size=pool_size,
        max_overflow=0,
        pool_timeout=_POOL_TIMEOUT_S,  # استخر پر ← 503 core.db.busy، نه انتظار بی‌پایان
        hide_parameters=True,
        pool_pre_ping=True,  # ۰۱ §۸ سناریوی ۲: اتصال شکسته پس از failover دور انداخته می‌شود
    )
    event.listen(engine.sync_engine, "before_cursor_execute", _guard_statements)
    event.listen(engine.sync_engine, "connect", lambda adapted, _record: unready.discard(adapted.driver_connection))
    return engine


def runtime_engine(settings: Settings) -> AsyncEngine:
    """engine زمان اجرا برای صفحهٔ همین فرایند (`hk_app` در صفحهٔ داده، `hk_platform_app` در صفحهٔ کنترل)."""
    return _engine_for(settings, settings.database.url_primary, "")


def _engine_for(settings: Settings, ref: SecretRef, suffix: str) -> AsyncEngine:
    db = settings.database
    return async_engine(
        settings.resolve_dsn(ref),
        prepare_threshold=db.prepare_threshold,
        pool_size=db.pool_size,
        application_name=f"hk-{settings.role}{suffix}",
    )


class DbPurpose(StrEnum):
    PRIMARY = "primary"  # hk_app
    REPLICA = "replica"  # hk_reports روی replica
    DISPATCHER = "dispatcher"  # hk_dispatcher: claim و نگهداری صف‌ها


class DbRouter:
    """engineهای سلول این فرایند. هر فرایند یک سلول دارد؛ مسیریابی میان سلول‌ها کار Caddy و TenantRouter است."""

    def __init__(self, settings: Settings) -> None:
        db = settings.database
        self.cell_id = settings.cell_id or LOCAL_CELL
        self._engines: dict[DbPurpose, AsyncEngine] = {DbPurpose.PRIMARY: runtime_engine(settings)}
        if db.url_replica is not None:
            self._engines[DbPurpose.REPLICA] = _engine_for(settings, db.url_replica, "-report")
        if db.url_dispatcher is not None:
            self._engines[DbPurpose.DISPATCHER] = _engine_for(settings, db.url_dispatcher, "-dispatcher")

    @property
    def primary(self) -> AsyncEngine:
        return self._engines[DbPurpose.PRIMARY]

    @property
    def dispatcher(self) -> AsyncEngine:
        engine = self._engines.get(DbPurpose.DISPATCHER)
        if engine is None:
            raise RuntimeError("this process has no hk_dispatcher connection (db.url_dispatcher)")
        return engine

    def engine(self, cell_id: str, mode: TxMode) -> AsyncEngine:
        """گزارش به replica می‌رود؛ نصب بی replica همان اتصال اصلی را با تراکنش READ ONLY به کار می‌برد."""
        if cell_id != self.cell_id:
            raise RuntimeError(f"tenant belongs to cell {cell_id!r}, this process serves {self.cell_id!r}")
        if mode is TxMode.REPORT:
            return self._engines.get(DbPurpose.REPLICA, self.primary)
        return self.primary

    async def dispose(self) -> None:
        for engine in self._engines.values():
            await engine.dispose()


def migrate_engine(dsn: str) -> Engine:
    """engine همگام migrate: اتصال مستقیم، بی‌استخر و بی‌prepared statement (اسکریپت‌های چنددستوری)."""

    def connect() -> psycopg.Connection[Any]:
        return psycopg.connect(dsn, prepare_threshold=None, application_name="hk-migrate")

    return create_engine("postgresql+psycopg://", creator=connect, poolclass=NullPool, hide_parameters=True)
