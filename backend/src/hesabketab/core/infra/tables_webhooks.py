"""ستون‌های webhook که کد می‌خواند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import ARRAY, Boolean, DateTime, Integer, LargeBinary, SmallInteger, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import JSONB

__all__ = ["SENT_EVENT", "WEBHOOK_DELIVERY", "WEBHOOK_ENDPOINT"]

_TIME = DateTime(timezone=True)

WEBHOOK_ENDPOINT = table(
    "webhook_endpoint",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("url", Text),
    column("description", Text),
    column("event_types", ARRAY(Text)),
    column("api_version", Text),
    column("status", Text),
    column("disabled_reason", Text),
    column("secret_sealed", LargeBinary),
    column("secret_prev_sealed", LargeBinary),
    column("secret_prev_expires_at", _TIME),
    column("failure_streak", Integer),
    column("first_failure_at", _TIME),
    column("allow_private_network", Boolean),
    column("created_by", Uuid),
    column("created_at", _TIME),
    column("updated_at", _TIME),
    column("row_version", Integer),
    schema="core",
)
WEBHOOK_DELIVERY = table(
    "webhook_delivery",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("endpoint_id", Uuid),
    column("event_id", Uuid),
    column("status", Text),
    column("attempts", Integer),
    column("next_attempt_at", _TIME),
    column("lease_owner", Text),
    column("lease_expires_at", _TIME),
    column("last_response_status", SmallInteger),
    column("last_response_ms", Integer),
    column("last_error", Text),
    column("created_at", _TIME),
    column("succeeded_at", _TIME),
    schema="core",
)
SENT_EVENT = table(  # فقط خواندن؛ رویداد را UnitOfWork می‌نویسد
    "outbox_event",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("seq", Integer),
    column("event_type", Text),
    column("aggregate_id", Uuid),
    column("company_id", Uuid),
    column("payload", JSONB),
    column("occurred_at", _TIME),
    schema="core",
)
