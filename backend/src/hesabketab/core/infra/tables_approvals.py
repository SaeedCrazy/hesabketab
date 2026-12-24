"""ستون‌های گردش تأیید که کد می‌خواند یا می‌نویسد؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import Boolean, DateTime, Integer, Interval, Numeric, SmallInteger, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

__all__ = ["APPROVAL_DECISION", "APPROVAL_POLICY", "APPROVAL_POLICY_STEP", "APPROVAL_REQUEST"]

_TIME = DateTime(timezone=True)

APPROVAL_POLICY = table(
    "approval_policy",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("subject_type", Text),
    column("company_id", Uuid),
    column("name", Text),
    column("priority", Integer),
    column("min_amount", Numeric),
    column("max_amount", Numeric),
    column("enforce_sod", Boolean),
    column("distinct_approvers", Boolean),
    column("expires_after", Interval),
    column("is_active", Boolean),
    column("version", Integer),
    column("created_at", _TIME),
    column("updated_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

APPROVAL_POLICY_STEP = table(
    "approval_policy_step",
    column("tenant_id", Uuid),
    column("policy_id", Uuid),
    column("step_no", SmallInteger),
    column("approver_kind", Text),
    column("role_id", Uuid),
    column("user_id", Uuid),
    column("permission_code", Text),
    column("min_approvals", SmallInteger),
    schema="core",
)

APPROVAL_REQUEST = table(
    "approval_request",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("subject_type", Text),
    column("subject_id", Uuid),
    column("subject_ref", Text),
    column("subject_fingerprint", Text),
    column("amount", Numeric),
    column("currency", Text),
    column("requested_by", Uuid),
    column("subject_created_by", Uuid),
    column("key_makers", ARRAY(Uuid)),
    column("policy_id", Uuid),
    column("policy_version", Integer),
    column("steps_snapshot", JSONB),
    column("enforce_sod", Boolean),
    column("distinct_approvers", Boolean),
    column("status", Text),
    column("current_step", SmallInteger),
    column("expires_at", _TIME),
    column("cancel_reason", Text),
    column("created_at", _TIME),
    column("decided_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

APPROVAL_DECISION = table(
    "approval_decision",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("request_id", Uuid),
    column("step_no", SmallInteger),
    column("decided_by", Uuid),
    column("decision", Text),
    column("comment", Text),
    column("decided_at", _TIME),
    schema="core",
)
