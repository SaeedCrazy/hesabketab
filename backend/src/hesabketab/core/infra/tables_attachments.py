"""ستون‌های پیوست که کد می‌خواند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/10_core.sql` است."""

from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, DateTime, Integer, LargeBinary, Text, Uuid, column, table

__all__ = ["ATTACHMENT", "ATTACHMENT_LINK"]

_TIME = DateTime(timezone=True)

ATTACHMENT = table(
    "attachment",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("storage_backend", Text),
    column("bucket", Text),
    column("object_key", Text),
    column("file_name", Text),
    column("declared_content_type", Text),
    column("sniffed_content_type", Text),
    column("size_bytes", BigInteger),
    column("sha256", LargeBinary),
    column("encryption_key_ref", Text),
    column("status", Text),
    column("av_engine", Text),
    column("av_signature_version", Text),
    column("av_result", Text),
    column("scanned_at", _TIME),
    column("purpose", Text),
    column("retention_class", Text),
    column("uploaded_by", Uuid),
    column("created_at", _TIME),
    column("uploaded_at", _TIME),
    column("deleted_at", _TIME),
    column("updated_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

ATTACHMENT_LINK = table(
    "attachment_link",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("attachment_id", Uuid),
    column("owner_module", Text),
    column("owner_type", Text),
    column("owner_id", Uuid),
    column("role", Text),
    column("is_locked", Boolean),
    column("created_by", Uuid),
    column("created_at", _TIME),
    schema="core",
)
