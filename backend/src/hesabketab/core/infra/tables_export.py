"""ستون‌های صدور و درون‌ریزی `.hkx` که کد می‌خواند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, LargeBinary, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import JSONB

__all__ = ["DEPLOYMENT", "EXPORT_BLOCKER", "TENANT_EXPORT", "TENANT_IMPORT"]

_TIME = DateTime(timezone=True)

TENANT_EXPORT = table(
    "tenant_export",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("purpose", Text),
    column("status", Text),
    column("requested_by", Uuid),
    column("requested_by_staff_id", Uuid),
    column("job_id", Uuid),
    column("include_secrets", Boolean),
    column("recipient_key_fingerprint", Text),
    column("format_version", Text),
    column("schema_version", Text),
    column("app_version", Text),
    column("object_key", Text),
    column("sha256", LargeBinary),
    column("size_bytes", BigInteger),
    column("manifest", JSONB),
    column("signature", LargeBinary),
    column("signing_key_id", Text),
    column("encryption_key_ref", Text),
    column("error", JSONB),
    column("created_at", _TIME),
    column("started_at", _TIME),
    column("completed_at", _TIME),
    column("expires_at", _TIME),
    column("updated_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

TENANT_IMPORT = table(
    "tenant_import",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("source_tenant_id", Uuid),
    column("source_export_id", Uuid),
    column("source_deployment", Text),
    column("mode", Text),
    column("manifest", JSONB),
    column("manifest_sha256", LargeBinary),
    column("signing_key_id", Text),
    column("signature_verified_at", _TIME),
    column("status", Text),
    column("verification", JSONB),
    column("performed_by_staff_id", Uuid),
    column("started_at", _TIME),
    column("completed_at", _TIME),
    schema="core",
)

EXPORT_BLOCKER = table(
    "export_blocker",
    column("tenant_id", Uuid),
    column("module", Text),
    column("released_at", _TIME),
    schema="core",
)

DEPLOYMENT = table(
    "deployment_info",
    column("install_id", Uuid),
    column("profile", Text),
    column("cell_id", Text),
    column("app_version", Text),
    column("schema_head", Text),
    schema="core",
)
