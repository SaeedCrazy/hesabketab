"""نوشتن داده‌های بستهٔ `.hkx` در تراکنش نگهداری (R-IMPORT؛ ۰۲ §۵.۱۵).

`session_replication_role = replica` تریگرها و کلیدهای خارجی را خاموش می‌کند و نقش `hk_migrator` RLS را دور می‌زند؛ فقط
CHECK، NOT NULL و UNIQUE می‌مانند. پس این فایل خودش `tenant_id` را می‌گذارد، ردیف مستأجر دیگر و ستون ناشناخته را رد می‌کند
و بقیه را `core.import_verify` پیش از COMMIT ثابت می‌کند.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import func, insert, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from hesabketab.core.domain.hkx import HkxError
from hesabketab.core.infra.export import CatalogColumn, CatalogTable, quote_identifier, read_catalog
from hesabketab.core.infra.tables_export import DEPLOYMENT, TENANT_IMPORT
from hesabketab.core.infra.tables_tenancy import TENANT

__all__ = ["ImportFinding", "ImportWriter", "TargetFacts"]

_BATCH_ROWS = 1000
_BATCH_BYTES = 8 << 20
# hash argon2id با ساختار درست که هیچ PINی به آن نمی‌رسد؛ مدیر PIN تازه می‌دهد
UNUSABLE_PHC = "$argon2id$v=19$m=65536,t=3,p=1$" + "A" * 22 + "$" + "A" * 43
_REPLACEMENTS: Mapping[str, str] = {"core.member_pin.pin_hash": f"'{UNUSABLE_PHC}'"}
_RANDOM: Mapping[str, str] = {
    "bytea": "uuid_send(gen_random_uuid()) || uuid_send(gen_random_uuid())",
    "text": "'withheld:' || gen_random_uuid()::text",
}


@dataclass(frozen=True, slots=True)
class ImportFinding:
    """یک ردیف `core.import_verify`."""

    object: str
    problem: str


@dataclass(frozen=True, slots=True)
class TargetFacts:
    schema_head: str
    profile: str


_VERIFY = text("SELECT object, problem FROM core.import_verify(:tenant)")  # فقط hk_migrator آن را اجرا می‌کند

_SHAPE = text("""
  SELECT a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod), a.attgenerated <> '', a.attnotnull
    FROM pg_catalog.pg_attribute a
   WHERE a.attrelid = CAST(:name AS regclass) AND a.attnum > 0 AND NOT a.attisdropped ORDER BY a.attnum""")
_REINDEX = text("""
  SELECT core.custom_field_reindex(e.entity_type) FROM core.custom_field_entity e
   WHERE EXISTS (SELECT 1 FROM core.custom_field_def d WHERE d.tenant_id = :tenant AND d.entity_type = e.entity_type)
   ORDER BY e.entity_type""")


class ImportWriter:
    def __init__(self, conn: AsyncConnection, tenant_id: UUID) -> None:
        self.conn = conn
        self.tenant_id = tenant_id

    # ------------------------------------------------------------ مقصد

    async def facts(self) -> TargetFacts:
        return TargetFacts(*(await self.conn.execute(select(DEPLOYMENT.c.schema_head, DEPLOYMENT.c.profile))).one())

    async def catalog(self) -> dict[str, CatalogTable]:
        return {table.name: table for table in await read_catalog(self.conn)}

    async def global_table(self, schema: str, table: str) -> CatalogTable:
        """جدولی که مال هیچ مستأجری نیست (هویت)؛ در رجیستری صدور هم نیست."""
        rows = await self.conn.execute(_SHAPE, {"name": f"{schema}.{table}"})
        return CatalogTable(schema, table, "core", "hook", 0, (), ("id",), tuple(CatalogColumn(*r) for r in rows))

    async def taken(self, slug: str) -> str | None:
        """مستأجر موجود هرگز بازنویسی نمی‌شود، و نشانی اینترنتی کسب‌وکار دیگر هم گرفته نمی‌شود."""
        found = (
            await self.conn.execute(
                select(TENANT.c.id, TENANT.c.slug).where((TENANT.c.id == self.tenant_id) | (TENANT.c.slug == slug))
            )
        ).all()
        if any(row.id == self.tenant_id for row in found):
            return "this tenant already exists here; an import never replaces a tenant"
        return f"the slug {slug!r} belongs to another tenant here" if found else None

    # ------------------------------------------------------------ درج

    async def add_tenant(self, values: Mapping[str, Any]) -> None:
        try:
            await self.conn.execute(insert(TENANT).values(id=self.tenant_id, status="provisioning", **values))
        except DBAPIError as exc:
            raise _refused("core.tenant", exc) from None

    async def add_import(self, values: Mapping[str, Any]) -> None:
        await self.conn.execute(
            insert(TENANT_IMPORT).values(tenant_id=self.tenant_id, source_tenant_id=self.tenant_id, **values)
        )

    async def insert(
        self,
        table: CatalogTable,
        lines: Iterable[str],
        *,
        columns: Collection[str] | None = None,
        withheld: Collection[str] = (),
    ) -> int:
        """ردیف‌های `to_jsonb`. `columns` ستون‌هایی است که هر ردیف باید داشته باشد؛ `withheld` راز جامانده است."""
        wanted = [c for c in table.stored if columns is None or c.name in columns]
        statement = text(_insert_sql(table, wanted, withheld))
        names = [c.name for c in wanted]
        params = {
            "tenant": str(self.tenant_id),
            "allowed": names,
            "required": [n for n in names if n not in set(withheld)],
        }
        total = 0
        for batch in _batches(lines):
            try:
                row = (await self.conn.execute(statement, params | {"lines": batch})).one()
            except DBAPIError as exc:
                raise _refused(table.name, exc) from None
            if row.foreign_rows:
                raise HkxError(f"{table.name}: {row.foreign_rows} rows belong to another tenant")
            if row.misshapen:
                raise HkxError(f"{table.name}: {row.misshapen} rows do not have the columns of the manifest")
            total += row.added
        return total

    # ------------------------------------------------------------ پایان

    async def reindex_custom_fields(self) -> None:
        await self.conn.execute(_REINDEX, {"tenant": self.tenant_id})

    async def verify(self) -> list[ImportFinding]:
        rows = await self.conn.execute(_VERIFY, {"tenant": self.tenant_id})
        return [ImportFinding(row.object, row.problem) for row in rows]

    async def clock(self) -> Any:
        return await self.conn.scalar(select(func.clock_timestamp()))


def _insert_sql(table: CatalogTable, columns: Sequence[CatalogColumn], withheld: Collection[str]) -> str:
    names = ", ".join(quote_identifier(c.name) for c in columns)
    values = ", ".join(_value(table, c, withheld) for c in columns)
    owned = any(c.name == "tenant_id" for c in columns)
    foreign = "j ->> 'tenant_id' IS DISTINCT FROM CAST(:tenant AS text)" if owned else "CAST(:tenant AS text) IS NULL"
    return f"""
      WITH src AS MATERIALIZED (SELECT CAST(x AS jsonb) AS j
                                      FROM string_to_table(CAST(:lines AS text), chr(10)) x),
           bad AS (SELECT count(*) FILTER (WHERE {foreign}) AS foreign_rows,
                          count(*) FILTER (WHERE jsonb_typeof(j) <> 'object'
                                              OR j - CAST(:allowed AS text[]) <> '{{}}'::jsonb
                                              OR NOT jsonb_exists_all(j, CAST(:required AS text[]))) AS misshapen
                     FROM src),
           ins AS (INSERT INTO {table.sql} ({names}) OVERRIDING SYSTEM VALUE
                   SELECT {values}
                     FROM src CROSS JOIN LATERAL jsonb_populate_record(CAST(NULL AS {table.sql}), src.j) r
                    WHERE (SELECT foreign_rows + misshapen FROM bad) = 0 RETURNING 1)
      SELECT (SELECT foreign_rows FROM bad) AS foreign_rows, (SELECT misshapen FROM bad) AS misshapen,
             (SELECT count(*) FROM ins) AS added"""  # noqa: S608 — نام جدول و ستون از کاتالوگ است


def _value(table: CatalogTable, column: CatalogColumn, withheld: Collection[str]) -> str:
    name = quote_identifier(column.name)
    if column.name == "tenant_id":
        return "CAST(CAST(:tenant AS text) AS uuid)"
    if column.name in withheld:
        replacement = _REPLACEMENTS.get(f"{table.name}.{column.name}") or _RANDOM.get(column.type)
        if replacement is None:
            raise HkxError(f"{table.name}.{column.name}: this version cannot replace a missing secret of this type")
        return f"CASE WHEN jsonb_exists(src.j, '{column.name}') THEN r.{name} ELSE {replacement} END"
    if column.type == "jsonb" and column.required:
        # `to_jsonb` مقدار `null` در jsonb را از NULL جدا نمی‌کند؛ ستون NOT NULL فقط اولی را می‌توانست داشته باشد
        return f"coalesce(r.{name}, 'null'::jsonb)"
    return f"r.{name}"


def _batches(lines: Iterable[str]) -> Iterable[str]:
    """چند خط در یک متن. آرایهٔ متن نه: psycopg هر آرایهٔ فرستاده را تا دور بعد GC در حافظه نگه می‌دارد."""
    batch: list[str] = []
    size = 0
    for line in lines:
        if batch and (len(batch) == _BATCH_ROWS or size + len(line) > _BATCH_BYTES):
            yield "\n".join(batch)
            batch, size = [], 0
        batch.append(line)
        size += len(line)
    if batch:
        yield "\n".join(batch)


def _refused(name: str, exc: DBAPIError) -> HkxError:
    """پیام خود پایگاه داده مقدار ردیف را دارد؛ فقط کد و نام قید گفته می‌شود."""
    diagnostic = getattr(exc.orig, "diag", None)
    constraint = getattr(diagnostic, "constraint_name", None) or getattr(diagnostic, "column_name", None)
    state = getattr(exc.orig, "sqlstate", None)
    return HkxError(f"{name}: the database refused a row (SQLSTATE {state}, {constraint or 'no constraint name'})")
