"""ستون‌های دورهٔ نگهداری، توقیف قانونی و درخواست دادهٔ شخصی؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import DateTime, Integer, Interval, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import JSONB

__all__ = ["DATA_REQUEST", "LEGAL_HOLD", "RETENTION_CLASS", "RETENTION_OVERRIDE", "SMS_USAGE"]

_TIME = DateTime(timezone=True)

RETENTION_CLASS = table(
    "retention_class",
    column("code", Text),
    column("basis", Text),
    column("default_period", Interval),
    column("rules_param_key", Text),
    column("min_period", Interval),
    column("max_period", Interval),
    column("action", Text),
    schema="core",
)

RETENTION_OVERRIDE = table(
    "retention_override",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("class_code", Text),
    column("period", Interval),
    column("set_by", Uuid),
    column("set_at", _TIME),
    column("row_version", Integer),
    column("updated_at", _TIME),
    schema="core",
)

LEGAL_HOLD = table(
    "legal_hold",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("scope", Text),
    column("company_id", Uuid),
    column("resource_type", Text),
    column("resource_id", Uuid),
    column("subject_type", Text),
    column("subject_id", Uuid),
    column("reason", Text),
    column("placed_by", Uuid),
    column("placed_by_staff_id", Uuid),
    column("placed_at", _TIME),
    column("released_at", _TIME),
    column("released_by", Uuid),
    schema="core",
)

DATA_REQUEST = table(
    "data_subject_request",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("subject_type", Text),
    column("subject_id", Uuid),
    column("request_type", Text),
    column("status", Text),
    column("requested_via", Text),
    column("requested_by", Uuid),
    column("approved_by", Uuid),
    column("decision_note", Text),
    column("plan", JSONB),
    column("result", JSONB),
    column("received_at", _TIME),
    column("decided_at", _TIME),
    column("completed_at", _TIME),
    column("updated_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

# بخش‌های پیامک ردیف‌های حذف‌شده؛ فقط تریگر حذف اعلان آن را زیاد می‌کند
SMS_USAGE = table("sms_usage", column("tenant_id", Uuid), column("purged_parts", Integer), schema="core")
