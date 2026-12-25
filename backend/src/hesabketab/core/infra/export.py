"""خواندن همهٔ داده‌های یک مستأجر از یک snapshot و ردیف‌های `core.tenant_export` (۰۲ §۵.۱۵).

نام جدول و ستون از کاتالوگ خود PostgreSQL می‌آید و با `quote_identifier` گذاشته می‌شود؛ هیچ نامی از ورودی کاربر نیست.
ردیف‌ها با مکان‌نمای سمت سرور می‌آیند و متنشان همان `to_jsonb(...)::text` است، پس هیچ عددی از `float` نمی‌گذرد.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import Row, case, func, insert, null, or_, select, text, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncConnection
from sqlalchemy.types import DateTime, Interval, Text

from hesabketab.contracts.control import ExportPurpose
from hesabketab.core.infra.tables_export import DEPLOYMENT, EXPORT_BLOCKER, TENANT_EXPORT
from hesabketab.core.infra.tables_jobs import JOB
from hesabketab.core.infra.tables_tenancy import TENANT
from hesabketab.kernel.context import TenantStatus
from hesabketab.kernel.db.fn import DbFn, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode

__all__ = [
    "BUILD",
    "CatalogColumn",
    "CatalogTable",
    "ExportReader",
    "ExportRepository",
    "ExportRow",
    "SnapshotFacts",
    "quote_identifier",
]

ExportStatus = Literal["queued", "running", "completed", "failed", "expired"]
BUILD = "core.export.build"  # نوع کار سازنده
_UNFINISHED = ("queued", "running")
_FETCH = 500
_E = TENANT_EXPORT.c

DRAIN = DbFn("core.tenant_write_drain", {"p_since": DateTime(timezone=True), "p_timeout": Interval()}, bool)


def quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True, slots=True)
class CatalogColumn:
    name: str
    type: str  # `format_type`
    generated: bool
    required: bool


@dataclass(frozen=True, slots=True)
class CatalogTable:
    """یک ردیف رجیستری صدور همراه شکل واقعی جدول."""

    schema: str
    table: str
    module: str
    mode: str
    order: int
    secret_columns: tuple[str, ...]
    key: tuple[str, ...]
    columns: tuple[CatalogColumn, ...]

    @property
    def name(self) -> str:
        return f"{self.schema}.{self.table}"

    @property
    def sql(self) -> str:
        return f"{quote_identifier(self.schema)}.{quote_identifier(self.table)}"

    @property
    def stored(self) -> tuple[CatalogColumn, ...]:
        """ستون مولد نه صادر می‌شود و نه درج؛ مقصد خودش می‌سازد."""
        return tuple(c for c in self.columns if not c.generated)


@dataclass(frozen=True, slots=True)
class SnapshotFacts:
    txid_snapshot: str
    pg_version: str
    schema_head: str
    app_version: str
    install_id: UUID
    placement: str


_CATALOG = text("""
  SELECT r.schema_name, r.table_name, r.module, r.mode, r.export_order, r.secret_columns,
         (SELECT array_agg(a.attname::text ORDER BY k.i)
            FROM pg_catalog.pg_constraint p CROSS JOIN LATERAL unnest(p.conkey) WITH ORDINALITY k(attnum, i)
            JOIN pg_catalog.pg_attribute a ON a.attrelid = p.conrelid AND a.attnum = k.attnum
           WHERE p.conrelid = c.oid AND p.contype = 'p') AS key,
         (SELECT jsonb_agg(jsonb_build_array(a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod),
                                             a.attgenerated <> '', a.attnotnull) ORDER BY a.attnum)
            FROM pg_catalog.pg_attribute a
           WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped) AS columns
    FROM core.export_table_registry r
    JOIN pg_catalog.pg_namespace n ON n.nspname = r.schema_name
    JOIN pg_catalog.pg_class c ON c.relnamespace = n.oid AND c.relname = r.table_name
   ORDER BY r.export_order, r.schema_name, r.table_name""")

_FACTS = select(
    func.pg_current_snapshot().cast(Text),
    func.current_setting("server_version"),
    DEPLOYMENT.c.schema_head,
    DEPLOYMENT.c.app_version,
    DEPLOYMENT.c.install_id,
    func.coalesce(DEPLOYMENT.c.cell_id, "local"),
)


async def read_catalog(conn: AsyncConnection) -> list[CatalogTable]:
    return [
        CatalogTable(
            schema=row.schema_name,
            table=row.table_name,
            module=row.module,
            mode=row.mode,
            order=row.export_order,
            secret_columns=tuple(row.secret_columns),
            key=tuple(row.key or ()),
            columns=tuple(CatalogColumn(*c) for c in row.columns),
        )
        for row in await conn.execute(_CATALOG)
    ]


class ExportReader:
    """خواندن در تراکنش صدور؛ فراخوان snapshot را باز کرده است."""

    def __init__(self, conn: AsyncConnection, tenant_id: UUID) -> None:
        self._conn = conn
        self._tenant_id = tenant_id

    async def facts(self) -> SnapshotFacts:
        row = (await self._conn.execute(_FACTS)).one()
        return SnapshotFacts(*row)

    async def tenant(self) -> Row[Any]:
        c = TENANT.c
        stmt = select(c.id, c.slug, c.display_name, c.deployment, c.locale, c.timezone).where(c.id == self._tenant_id)
        return (await self._conn.execute(stmt)).one()

    async def catalog(self) -> list[CatalogTable]:
        return await read_catalog(self._conn)

    async def has_rows(self, table: CatalogTable) -> bool:
        stmt = text(f"SELECT EXISTS (SELECT 1 FROM {table.sql} WHERE tenant_id = :tenant)")  # noqa: S608 — نام از کاتالوگ
        return bool(await self._conn.scalar(stmt, {"tenant": self._tenant_id}))

    async def held_secrets(self, table: CatalogTable) -> list[str]:
        """ستون‌های رازی که دست‌کم یک ردیف این مستأجر در آن‌ها مقدار دارد."""
        if not table.secret_columns:
            return []
        parts = ", ".join(f"bool_or({quote_identifier(c)} IS NOT NULL)" for c in table.secret_columns)
        stmt = text(f"SELECT {parts} FROM {table.sql} WHERE tenant_id = :tenant")  # noqa: S608 — نام از کاتالوگ
        row = (await self._conn.execute(stmt, {"tenant": self._tenant_id})).one()
        return [c for c, held in zip(table.secret_columns, row, strict=True) if held]

    async def rows(self, table: CatalogTable) -> AsyncIterator[str]:
        """راز مقداردار از ردیف برداشته می‌شود و راز تهی `null` می‌ماند؛ پس «نبود» در مقصد معنای روشن دارد."""
        dropped = [c.name for c in table.columns if c.generated] + list(table.secret_columns)
        empty = "".join(
            f" || CASE WHEN t.{quote_identifier(c)} IS NULL THEN jsonb_build_object(CAST(:s{i} AS text), NULL)"
            " ELSE '{}'::jsonb END"
            for i, c in enumerate(table.secret_columns)
        )
        order = ", ".join(f"t.{quote_identifier(c)}" for c in table.key) or "to_jsonb(t)::text"
        sql = f"""SELECT ((to_jsonb(t) - CAST(:dropped AS text[])){empty})::text
                    FROM {table.sql} t WHERE t.tenant_id = :tenant ORDER BY {order}"""  # noqa: S608 — نام از کاتالوگ
        params = {"tenant": self._tenant_id, "dropped": dropped}
        params |= {f"s{i}": c for i, c in enumerate(table.secret_columns)}
        async for line in stream_lines(self._conn, sql, params):
            yield line


async def stream_lines(conn: AsyncConnection, sql: str, params: Mapping[str, Any]) -> AsyncIterator[str]:
    """نخستین ستون هر ردیف، با مکان‌نمای سمت سرور."""
    result = await conn.stream(text(sql).execution_options(yield_per=_FETCH), dict(params))
    try:
        async for row in result:
            yield row[0]
    finally:
        await result.close()


# ---------------------------------------------------------------- core.tenant_export

_SUMMARY = (
    _E.id,
    _E.purpose,
    _E.status,
    _E.requested_by,
    _E.requested_by_staff_id,
    _E.job_id,
    _E.include_secrets,
    _E.recipient_key_fingerprint,
    _E.object_key,
    _E.sha256,
    _E.size_bytes,
    _E.signing_key_id,
    _E.encryption_key_ref,
    _E.error,
    _E.created_at,
    _E.started_at,
    _E.completed_at,
    _E.expires_at,
)


@dataclass(frozen=True, slots=True)
class ExportRow:
    id: UUID
    purpose: ExportPurpose
    status: ExportStatus
    requested_by: UUID | None
    requested_by_staff_id: UUID | None
    job_id: UUID | None
    include_secrets: bool
    recipient_key_fingerprint: str | None
    object_key: str | None
    sha256: bytes | None
    size_bytes: int | None
    signing_key_id: str | None
    encryption_key_ref: str | None
    error: dict[str, Any] | None
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    expires_at: datetime | None
    job_status: str | None  # None: کار پایان‌یافته دیگر نگه داشته نشده است

    @property
    def lost_to(self) -> ErrorCode | None:
        """صدور ناتمامی که هیچ کاری آن را پایان نمی‌دهد: چرا."""
        if self.status not in _UNFINISHED or self.job_status in _UNFINISHED:
            return None
        return ErrorCode.EXPORT_CANCELLED if self.job_status == "cancelled" else ErrorCode.JOB_WORKER_LOST

    def settled(self) -> ExportRow:
        """همین ردیف با نتیجهٔ واقعی‌اش؛ ردیف پایگاه داده را `close_abandoned` بعداً می‌بندد."""
        code = self.lost_to
        return self if code is None else replace(self, status="failed", error={"code": code.value})


_JOB_STATUS = select(JOB.c.status).where(JOB.c.tenant_id == _E.tenant_id, JOB.c.id == _E.job_id).scalar_subquery()


class ExportRepository:
    async def add(self, uow: UnitOfWork, values: Mapping[str, Any]) -> None:
        await uow.session.execute(insert(TENANT_EXPORT).values(tenant_id=uow.tenant_id, **values))

    async def get(self, uow: UnitOfWork, export_id: UUID, *, lock: bool = False) -> ExportRow | None:
        stmt = select(*_SUMMARY, _JOB_STATUS).where(_E.tenant_id == uow.tenant_id, _E.id == export_id)
        row = (await uow.session.execute(stmt.with_for_update(of=TENANT_EXPORT) if lock else stmt)).one_or_none()
        return None if row is None else ExportRow(*row)

    async def serialize(self, uow: UnitOfWork) -> None:
        """دو درخواست هم‌زمان یک کسب‌وکار پشت سر هم می‌شوند تا هر دو «هیچ صدوری در جریان نیست» را نبینند."""
        key = func.hashtextextended(f"core.export:{uow.tenant_id}", 0)
        await uow.session.execute(select(func.pg_advisory_xact_lock(key)))

    async def unfinished(self, uow: UnitOfWork) -> UUID | None:
        stmt = select(_E.id).where(_E.tenant_id == uow.tenant_id, _E.status.in_(_UNFINISHED)).limit(1)
        found: UUID | None = await uow.session.scalar(stmt)
        return found

    async def close_abandoned(self, uow: UnitOfWork) -> list[ExportRow]:
        """صدوری که کارش دیگر زنده نیست (کارگر در آخرین تلاش کشته شده یا کار لغو شده) شکست‌خورده است، نه «در جریان»."""
        cancelled, lost = ErrorCode.EXPORT_CANCELLED.value, ErrorCode.JOB_WORKER_LOST.value
        code = case((_JOB_STATUS == "cancelled", cancelled), else_=lost)
        stmt = (
            update(TENANT_EXPORT)
            .where(_E.tenant_id == uow.tenant_id, _E.status.in_(_UNFINISHED))
            .where(func.coalesce(_JOB_STATUS, "gone").not_in(_UNFINISHED))
            .values(status="failed", error=func.jsonb_build_object("code", code, type_=JSONB))
            .returning(*_SUMMARY, _JOB_STATUS)
        )
        return [ExportRow(*row) for row in await uow.session.execute(stmt)]

    async def blocked_by(self, uow: UnitOfWork) -> str | None:
        """ماژولی که همین حالا نمی‌گذارد خروجی گرفته شود. تریگر `tenant_export` همین را فقط هنگام درخواست می‌سنجد."""
        c = EXPORT_BLOCKER.c
        stmt = select(c.module).where(c.tenant_id == uow.tenant_id, c.released_at.is_(None)).limit(1)
        found: str | None = await uow.session.scalar(stmt)
        return found

    async def exporting_since(self, uow: UnitOfWork) -> datetime | None:
        """از کی حصار نوشتن بسته است؛ None: مستأجر `exporting` نیست."""
        c = TENANT.c
        stmt = select(c.status_since).where(c.id == uow.tenant_id, c.status == TenantStatus.EXPORTING.value)
        found: datetime | None = await uow.session.scalar(stmt)
        return found

    async def complete(self, uow: UnitOfWork, export_id: UUID, values: Mapping[str, Any]) -> None:
        """بسته از همین لحظه تا پایان دورهٔ نگهداری «بستهٔ خروجی» این کسب‌وکار دانلودشدنی است."""
        kept = func.core.retention_period(uow.tenant_id, "tenant_export")
        done = {"status": "completed", "completed_at": func.now(), "expires_at": func.now() + kept, "error": null()}
        await self.set(uow, export_id, {**values, **done})

    async def set(self, uow: UnitOfWork, export_id: UUID, values: Mapping[str, Any]) -> None:
        stmt = update(TENANT_EXPORT).where(_E.tenant_id == uow.tenant_id, _E.id == export_id).values(**values)
        await uow.session.execute(stmt)

    async def alive(self, uow: UnitOfWork) -> frozenset[UUID]:
        """صدورهایی که شیء دارند یا در حال ساخت‌اند؛ شیء دیگری زیر `exports/` بی‌صاحب است."""
        stmt = select(_E.id).where(_E.tenant_id == uow.tenant_id, _E.status.in_((*_UNFINISHED, "completed")))
        return frozenset(await uow.session.scalars(stmt))

    async def expired(self, uow: UnitOfWork, cutoff: datetime, limit: int) -> list[tuple[UUID, str]]:
        """بسته‌هایی که پیش از `cutoff` ساخته شده‌اند یا مهلت خودشان گذشته، و هنوز شیء دارند."""
        past = or_(_E.expires_at <= func.now(), _E.completed_at < cutoff)
        stmt = (
            select(_E.id, _E.object_key)
            .where(_E.tenant_id == uow.tenant_id, _E.status == "completed", past)
            .order_by(_E.expires_at)
            .limit(limit)
        )
        return [(row.id, row.object_key) for row in await uow.session.execute(stmt)]

    async def forget(self, uow: UnitOfWork, ids: Collection[UUID]) -> None:
        """ردیف می‌ماند (چه کسی، کی، چه هدفی)؛ کلید و نشانی شیء می‌رود و بسته دیگر باز نمی‌شود."""
        stmt = (
            update(TENANT_EXPORT)
            .where(_E.tenant_id == uow.tenant_id, _E.id.in_(ids), _E.status == "completed")
            .values(
                status="expired",
                object_key=null(),
                encryption_key_ref=null(),
            )
        )
        await uow.session.execute(stmt)

    async def drain(self, uow: UnitOfWork, longest: timedelta) -> bool:
        """صبر تا پایان هر تراکنشی که پیش از این لحظه آغاز شده است (INV-EXP-04)."""
        now = await uow.session.scalar(select(func.clock_timestamp()))
        return await call_one(uow, DRAIN, p_since=now, p_timeout=longest)
