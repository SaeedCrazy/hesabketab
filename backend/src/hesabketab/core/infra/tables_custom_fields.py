"""ستون‌های فیلد سفارشی که کد می‌خواند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, SmallInteger, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import JSONB

__all__ = ["CUSTOM_FIELD_DEF", "CUSTOM_FIELD_ENTITY", "CUSTOM_FIELD_INDEX", "PERMISSION_CODE"]

CUSTOM_FIELD_ENTITY = table(
    "custom_field_entity",
    column("entity_type", Text),
    column("module", Text),
    column("max_fields", SmallInteger),
    schema="core",
)

CUSTOM_FIELD_DEF = table(
    "custom_field_def",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("entity_type", Text),
    column("code", Text),
    column("label_fa", Text),
    column("label_en", Text),
    column("data_type", Text),
    column("ref_entity", Text),
    column("options", JSONB(none_as_null=True)),
    column("is_required", Boolean),
    column("default_value", JSONB(none_as_null=True)),
    column("max_length", Integer),
    column("min_value", Numeric),
    column("max_value", Numeric),
    column("is_indexed", Boolean),
    column("read_permission", Text),
    column("write_permission", Text),
    column("position", Integer),
    column("status", Text),
    column("created_at", DateTime(timezone=True)),
    column("updated_at", DateTime(timezone=True)),
    column("row_version", Integer),
    schema="core",
)

CUSTOM_FIELD_INDEX = table(
    "custom_field_index",
    column("entity_type", Text),
    column("field_id", Uuid),
    column("entity_id", Uuid),
    column("value_text", Text),
    column("value_num", Numeric),
    column("value_date", Date),
    column("value_bool", Boolean),
    schema="core",
)

PERMISSION_CODE = table("permission", column("code", Text), schema="core")
