"""ستون‌های ممیزی که کد می‌خواند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import BigInteger, DateTime, LargeBinary, SmallInteger, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import INET, JSONB

__all__ = ["AUDIT_ANCHOR", "AUDIT_CHAIN_HEAD", "AUDIT_CHECKPOINT", "AUDIT_LOG", "TENANT_REF"]

AUDIT_LOG = table(
    "audit_log",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("chain_no", SmallInteger),
    column("seq", BigInteger),
    column("occurred_at", DateTime(timezone=True)),
    column("recorded_at", DateTime(timezone=True)),
    column("actor_kind", Text),
    column("actor_user_id", Uuid),
    column("act_staff_id", Uuid),
    column("impersonation_session_id", Uuid),
    column("session_id", Uuid),
    column("api_key_id", Uuid),
    column("device_id", Uuid),
    column("request_id", Text),
    column("ip", INET),
    column("user_agent", Text),
    column("action", Text),
    column("resource_type", Text),
    column("resource_id", Uuid),
    column("company_id", Uuid),
    column("branch_id", Uuid),
    column("outcome", Text),
    column("reason", Text),
    column("details", Text),
    column("details_sha256", LargeBinary),
    column("prev_hash", LargeBinary),
    column("row_hash", LargeBinary),
    schema="core",
)

AUDIT_CHAIN_HEAD = table(
    "audit_chain_head",
    column("chain_no", SmallInteger),
    column("last_seq", BigInteger),
    column("last_hash", LargeBinary),
    schema="core",
)

AUDIT_CHECKPOINT = table(
    "audit_checkpoint",
    column("id", Uuid),
    column("chain_no", SmallInteger),
    column("seq", BigInteger),
    column("row_hash", LargeBinary),
    column("verified_from_seq", BigInteger),
    column("result", Text),
    column("problems", JSONB),
    column("verified_at", DateTime(timezone=True)),
    schema="core",
)

AUDIT_ANCHOR = table(
    "audit_anchor",
    column("checkpoint_id", Uuid),
    column("target", Text),
    column("anchor_ref", Text),
    column("published_at", DateTime(timezone=True)),
    schema="core",
)

# فهرست مستأجرها برای `hk verify audit --all-tenants` با نقش dispatcher
TENANT_REF = table("tenant", column("id", Uuid), column("slug", Text), column("status", Text), schema="core")
