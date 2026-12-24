"""ستون‌های تنظیمات که کد می‌خواند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import ARRAY, DateTime, Integer, Numeric, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import JSONB

__all__ = ["BRANCH_REF", "COMPANY_REF", "SETTING_DEF", "SETTING_HISTORY", "SETTING_VALUE"]

SETTING_DEF = table(
    "setting_def",
    column("key", Text),
    column("module", Text),
    column("value_type", Text),
    column("enum_values", ARRAY(Text)),
    column("min_value", Numeric),
    column("max_value", Numeric),
    column("max_length", Integer),
    column("json_schema", JSONB),
    column("allowed_levels", ARRAY(Text)),
    column("default_value", JSONB),
    column("read_permission", Text),
    column("write_permission", Text),
    column("description_key", Text),
    column("deprecated_at", DateTime(timezone=True)),
    column("platform_cap_key", Text),
    schema="core",
)

SETTING_VALUE = table(
    "setting_value",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("setting_key", Text),
    column("level", Text),
    column("company_id", Uuid),
    column("branch_id", Uuid),
    column("user_id", Uuid),
    column("value", JSONB),
    column("updated_by", Uuid),
    column("row_version", Integer),
    schema="core",
)

SETTING_HISTORY = table(
    "setting_history",
    column("id", Uuid),
    column("setting_key", Text),
    column("level", Text),
    column("company_id", Uuid),
    column("branch_id", Uuid),
    column("op", Text),
    column("old_value", JSONB),
    column("new_value", JSONB),
    column("version", Integer),
    column("changed_by", Uuid),
    column("changed_at", DateTime(timezone=True)),
    schema="core",
)

# فقط برای دیدن این‌که شرکت یا شعبه در همین مستأجر هست
COMPANY_REF = table("company", column("id", Uuid), schema="core")
BRANCH_REF = table("branch", column("id", Uuid), column("company_id", Uuid), schema="core")
