"""INV-TEN-07: هر جدول مستأجری در `core.export_table_registry` ثبت است؛ جدول ثبت‌نشده در جابه‌جایی مستأجر گم می‌شود."""

from __future__ import annotations

import pytest
from tests.support.database import Database
from tests.support.security import assert_caught, lint

from hesabketab.registry import load_specs

pytestmark = pytest.mark.db


@pytest.mark.inv("INV-TEN-07")
def test_every_tenant_table_is_registered(db: Database) -> None:
    assert lint(db, "tenant_table_not_in_export_registry") == []
    assert_caught(
        db,
        "tenant_table_not_in_export_registry",
        "CREATE TABLE sales.zz_probe (tenant_id uuid NOT NULL, id uuid NOT NULL)",
    )


@pytest.mark.inv("INV-TEN-07")
def test_registry_names_only_existing_tables_and_columns(db: Database) -> None:
    with db.admin() as conn:
        stale = conn.execute(
            """
            SELECT r.schema_name || '.' || r.table_name AS name, x AS missing
              FROM core.export_table_registry r
              LEFT JOIN pg_class c ON c.relname = r.table_name AND c.relnamespace::regnamespace::text = r.schema_name
              CROSS JOIN LATERAL unnest(r.pii_columns || r.secret_columns || 'tenant_id'::text) x
             WHERE c.oid IS NULL OR NOT EXISTS (
                   SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attname = x AND NOT a.attisdropped)
             ORDER BY 1, 2
            """
        ).fetchall()
    assert stale == []


@pytest.mark.inv("INV-TEN-07")
def test_specs_and_registry_agree(db: Database) -> None:
    """هر جدولی که یک `ModuleSpec` برای صدور اعلام می‌کند همان ردیف پایگاه داده است (حالت، ترتیب و ستون‌ها)."""
    with db.admin() as conn:
        rows = conn.execute(
            "SELECT schema_name || '.' || table_name, module, mode, export_order,"
            "       array_to_string(pii_columns, ','), array_to_string(secret_columns, ',')"
            "  FROM core.export_table_registry"
        ).fetchall()
    registered = {row[0]: row[1:] for row in rows}
    for spec in load_specs():
        for table in spec.export_tables:
            declared = (spec.name, table.mode, table.order, ",".join(table.pii_columns), ",".join(table.secret_columns))
            assert registered.get(table.table) == declared, table.table
