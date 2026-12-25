"""ستون‌های مستأجر، شرکت، شعبه و حالت مطلوب که کد می‌خواند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql` است."""

from __future__ import annotations

from sqlalchemy import BigInteger, Boolean, Integer, LargeBinary, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import DateTime

__all__ = ["BRANCH", "COMPANY", "ENTITLEMENT", "PROVISIONING", "STATE_DOCUMENT", "TENANT"]

_TIME = DateTime(timezone=True)

TENANT = table(
    "tenant",
    column("id", Uuid),
    column("slug", Text),
    column("display_name", Text),
    column("status", Text),
    column("status_since", DateTime(timezone=True)),
    column("deployment", Text),
    column("locale", Text),
    column("timezone", Text),
    schema="core",
)

COMPANY = table(
    "company",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("code", Text),
    column("name", Text),
    column("legal_name", Text),
    column("entity_type", Text),
    column("national_id", Text),
    column("economic_code", Text),
    column("base_currency", Text),
    column("kind", Text),
    column("is_active", Boolean),
    column("created_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

BRANCH = table(
    "branch",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("code", Text),
    column("name", Text),
    column("is_active", Boolean),
    column("created_at", _TIME),
    column("row_version", Integer),
    schema="core",
)

PROVISIONING = table(
    "tenant_provisioning",
    column("tenant_id", Uuid),
    column("command_id", Uuid),
    column("status", Text),
    column("steps", JSONB),
    column("owner_user_id", Uuid),
    column("company_id", Uuid),
    column("error", JSONB),
    column("updated_at", _TIME),
    schema="core",
)

STATE_DOCUMENT = table(
    "tenant_desired_state",
    column("tenant_id", Uuid),
    column("version", BigInteger),
    column("document", Text),
    column("doc_sha256", LargeBinary),
    column("kid", Text),
    column("applied_at", _TIME),
    schema="core",
)

ENTITLEMENT = table(
    "tenant_entitlement",
    column("tenant_id", Uuid),
    column("feature_key", Text),
    column("enabled", Boolean),
    column("limit_value", BigInteger),
    column("enforcement", Text),
    schema="core",
)
