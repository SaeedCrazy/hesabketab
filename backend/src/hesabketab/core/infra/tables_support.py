"""ستون‌های رضایت پشتیبانی و جلسهٔ آن (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import Integer, LargeBinary, SmallInteger, Text, Uuid, column, table
from sqlalchemy.types import DateTime

__all__ = ["IMPERSONATION_SESSION", "SUPPORT_GRANT"]

_TIME = DateTime(timezone=True)

SUPPORT_GRANT = table(
    "support_access_grant",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("granted_by", Uuid),
    column("grantee_kind", Text),
    column("access_mode", Text),
    column("reason", Text),
    column("ticket_ref", Text),
    column("max_session_minutes", SmallInteger),
    column("starts_at", _TIME),
    column("expires_at", _TIME),
    column("revoked_at", _TIME),
    column("revoked_by", Uuid),
    column("created_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

IMPERSONATION_SESSION = table(
    "impersonation_session",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("grant_id", Uuid),
    column("grantee_kind", Text),
    column("staff_id", Uuid),
    column("staff_display_name", Text),
    column("assertion_jti", Text),
    column("token_hash", LargeBinary),
    column("reason", Text),
    column("ticket_ref", Text),
    column("mode", Text),
    column("write_approver_staff_id", Uuid),
    column("target_user_id", Uuid),
    column("started_at", _TIME),
    column("expires_at", _TIME),
    column("ended_at", _TIME),
    column("end_reason", Text),
    schema="core",
)
