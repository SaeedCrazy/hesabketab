"""ستون‌های شماره‌گذاری که کد می‌خواند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/10_core.sql` است.

شمارنده، رزرو و دفتر شماره فقط خواندنی‌اند: `hk_app` روی آن‌ها حق نوشتن ندارد و همه از توابع `core.number_*` می‌گذرد.
"""

from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, Text, Uuid, column, table

__all__ = [
    "BRANCH_CODE",
    "COMPANY_CODE",
    "DEVICE_PLACE",
    "NUMBER_COUNTER",
    "NUMBER_ISSUED",
    "NUMBER_RESERVATION",
    "NUMBER_SERIES",
]

NUMBER_SERIES = table(
    "number_series",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("code", Text),
    column("name", Text),
    column("doc_type", Text),
    column("scope", Text),
    column("branch_id", Uuid),
    column("device_id", Uuid),
    column("allocation", Text),
    column("pattern", Text),
    column("prefix", Text),
    column("reset_policy", Text),
    column("start_value", BigInteger),
    column("is_default", Boolean),
    column("is_active", Boolean),
    column("created_at", DateTime(timezone=True)),
    column("updated_at", DateTime(timezone=True)),
    column("row_version", Integer),
    schema="core",
)

NUMBER_COUNTER = table(
    "number_counter",
    column("series_id", Uuid),
    column("period_key", Text),
    column("next_value", BigInteger),
    schema="core",
)

NUMBER_ISSUED = table(
    "number_issued",
    column("series_id", Uuid),
    column("period_key", Text),
    column("formatted", Text),
    column("status", Text),
    schema="core",
)

NUMBER_RESERVATION = table(
    "number_reservation",
    column("id", Uuid),
    column("series_id", Uuid),
    column("period_key", Text),
    column("device_id", Uuid),
    column("range_start", BigInteger),
    column("range_end", BigInteger),
    column("status", Text),
    column("reserved_by", Uuid),
    column("reserved_at", DateTime(timezone=True)),
    column("closed_at", DateTime(timezone=True)),
    column("close_reason", Text),
    schema="core",
)

# فقط آنچه متن شماره و سنجش جای دستگاه می‌خواهد؛ خود این جدول‌ها مال ناحیه‌های دیگرند
COMPANY_CODE = table("company", column("id", Uuid), column("code", Text), schema="core")
BRANCH_CODE = table("branch", column("id", Uuid), column("company_id", Uuid), column("code", Text), schema="core")
DEVICE_PLACE = table("device", column("id", Uuid), column("company_id", Uuid), column("branch_id", Uuid), schema="core")
