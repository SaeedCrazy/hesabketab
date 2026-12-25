"""ستون‌های ناحیهٔ کار که کد می‌خواند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import Boolean, DateTime, Integer, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import JSONB

__all__ = ["EVENT_SUBSCRIBER", "JOB", "JOB_SCHEDULE", "TENANT"]

JOB = table(
    "job",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("queue", Text),
    column("kind", Text),
    column("status", Text),
    column("run_after", DateTime(timezone=True)),
    column("attempts", Integer),
    column("max_attempts", Integer),
    column("last_error", JSONB),
    column("result", JSONB),
    column("progress", JSONB),
    column("created_at", DateTime(timezone=True)),
    column("started_at", DateTime(timezone=True)),
    column("finished_at", DateTime(timezone=True)),
    column("created_by", Uuid),
    column("dedupe_key", Text),
    column("schedule_id", Uuid),
    column("row_version", Integer),
    schema="core",
)

JOB_SCHEDULE = table(
    "job_schedule",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("code", Text),
    column("kind", Text),
    column("queue", Text),
    column("cron", Text),
    column("timezone", Text),
    column("jalali_filter", Text),
    column("payload", JSONB),
    column("next_fire_at", DateTime(timezone=True)),
    column("last_fired_at", DateTime(timezone=True)),
    column("max_attempts", Integer),
    column("is_enabled", Boolean),
    column("is_system", Boolean),
    column("created_by", Uuid),
    column("row_version", Integer),
    schema="core",
)

TENANT = table("tenant", column("id", Uuid), column("slug", Text), column("status", Text), schema="core")

EVENT_SUBSCRIBER = table("event_subscriber", column("subscriber", Text), column("max_attempts", Integer), schema="core")
