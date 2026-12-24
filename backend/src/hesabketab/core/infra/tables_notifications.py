"""ستون‌های اعلان که کد می‌خواند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import ARRAY, BigInteger, Boolean, DateTime, Integer, SmallInteger, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import JSONB

__all__ = [
    "DESIRED_STATE",
    "IMPERSONATION_SESSION",
    "NOTIFICATION",
    "NOTIFICATION_CATEGORY",
    "NOTIFICATION_PREFERENCE",
    "NOTIFICATION_TEMPLATE",
    "NOTIFICATION_TEMPLATE_DEF",
]

_TIME = DateTime(timezone=True)

NOTIFICATION_CATEGORY = table(
    "notification_category",
    column("code", Text),
    column("module", Text),
    column("is_mandatory", Boolean),
    column("is_security", Boolean),
    column("default_channels", ARRAY(Text)),
    column("description_key", Text),
    schema="core",
)

NOTIFICATION_TEMPLATE_DEF = table(
    "notification_template_def",
    column("id", Uuid),
    column("code", Text),
    column("category", Text),
    column("channel", Text),
    column("locale", Text),
    column("subject", Text),
    column("body", Text),
    column("sms_pattern_code", Text),
    column("variables", ARRAY(Text)),
    column("runtime_variables", ARRAY(Text)),
    column("tenant_overridable", Boolean),
    schema="core",
)

NOTIFICATION_TEMPLATE = table(
    "notification_template",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("code", Text),
    column("channel", Text),
    column("locale", Text),
    column("subject", Text),
    column("body", Text),
    column("is_active", Boolean),
    column("updated_by", Uuid),
    column("updated_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

NOTIFICATION = table(
    "notification",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("category", Text),
    column("template_code", Text),
    column("channel", Text),
    column("locale", Text),
    column("recipient_user_id", Uuid),
    column("recipient_address", Text),
    column("params", JSONB),
    column("rendered_subject", Text),
    column("rendered_body", Text),
    column("status", Text),
    column("held_reason", Text),
    column("dedupe_key", Text),
    column("provider", Text),
    column("provider_message_id", Text),
    column("attempts", SmallInteger),
    column("last_error", JSONB),
    column("resource_type", Text),
    column("resource_id", Uuid),
    column("created_at", _TIME),
    column("sent_at", _TIME),
    column("read_at", _TIME),
    column("expires_at", _TIME),
    column("updated_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

NOTIFICATION_PREFERENCE = table(
    "notification_preference",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("user_id", Uuid),
    column("category", Text),
    column("channel", Text),
    column("enabled", Boolean),
    schema="core",
)

DESIRED_STATE = table(
    "tenant_desired_state",
    column("tenant_id", Uuid),
    column("version", BigInteger),
    column("document", Text),
    schema="core",
)

IMPERSONATION_SESSION = table(
    "impersonation_session",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("staff_display_name", Text),
    column("reason", Text),
    column("expires_at", _TIME),
    schema="core",
)
