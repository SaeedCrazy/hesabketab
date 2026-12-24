"""ستون‌های `rules.*` که کد می‌خواند یا می‌نویسد (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/50_compliance.sql` است.

`hk_app` جدول‌های سراسری را فقط می‌خواند (INV-RUL-11)؛ نویسندهٔ آن‌ها نصب‌کنندهٔ بسته با نقش `hk_migrator` است.
"""

from __future__ import annotations

from sqlalchemy import ARRAY, Boolean, Date, DateTime, Integer, LargeBinary, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import JSONB

__all__ = [
    "CALC_SNAPSHOT",
    "GOLDEN_RUN",
    "GOLDEN_TEST",
    "PACKAGE",
    "PACKAGE_EVENT",
    "PARAM_DEF",
    "PARAM_OVERRIDE",
    "PARAM_VALUE",
]

_UTC = DateTime(timezone=True)

PARAM_DEF = table(
    "param_def",
    column("key", Text),
    column("domain", Text),
    column("package_code", Text),
    column("value_type", Text),
    column("unit", Text),
    column("enum_values", ARRAY(Text)),
    column("qualifier_kind", Text),
    column("override_policy", Text),
    column("override_levels", ARRAY(Text)),
    column("description_key", Text),
    column("introduced_in", Text),
    column("deprecated_at", _UTC),
    column("value_fields", JSONB),
    schema="rules",
)

PACKAGE = table(
    "package",
    column("id", Uuid),
    column("code", Text),
    column("jurisdiction", Text),
    column("version", Text),
    column("seq", Integer),
    column("covers_from", Date),
    column("covers_to", Date),
    column("status", Text),
    column("min_engine_version", Text),
    column("payload_sha256", LargeBinary),
    column("hksb_sha256", LargeBinary),
    column("signer_kid", Text),
    column("published_at", _UTC),
    column("authored_by", Text),
    column("approved_by", ARRAY(Text)),
    column("review_due_on", Date),
    column("changelog_fa", Text),
    column("installed_via", Text),
    column("installed_at", _UTC),
    column("activated_at", _UTC),
    column("superseded_at", _UTC),
    column("ended_at", _UTC),
    column("end_reason", Text),
    schema="rules",
)

PARAM_VALUE = table(
    "param_value",
    column("id", Uuid),
    column("package_id", Uuid),
    column("key", Text),
    column("qualifier", Text),
    column("effective_from", Date),
    column("effective_to", Date),
    column("value", JSONB),
    column("approved_on", Date),
    column("source_ref", Text),
    column("source_url", Text),
    column("source_doc_sha256", LargeBinary),
    column("confidence", Text),
    column("verified_official", Boolean),
    column("note_fa", Text),
    schema="rules",
)

GOLDEN_TEST = table(
    "golden_test",
    column("package_id", Uuid),
    column("code", Text),
    column("calculator", Text),
    column("as_of", Date),
    column("input", JSONB),
    column("expected", JSONB),
    column("signed_by", Text),
    schema="rules",
)

GOLDEN_RUN = table(
    "golden_run",
    column("id", Uuid),
    column("package_id", Uuid),
    column("engine_version", Text),
    column("runner", Text),
    column("total", Integer),
    column("passed", Integer),
    column("failed", Integer),
    column("outcome", Text),
    column("failures", JSONB),
    column("started_at", _UTC),
    column("finished_at", _UTC),
    schema="rules",
)

PACKAGE_EVENT = table(
    "package_event",
    column("id", Uuid),
    column("package_id", Uuid),
    column("to_status", Text),
    column("occurred_at", _UTC),
    schema="rules",
)

PARAM_OVERRIDE = table(
    "param_override",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("scope_level", Text),
    column("company_id", Uuid),
    column("workshop_ref", Uuid),
    column("key", Text),
    column("qualifier", Text),
    column("effective_from", Date),
    column("effective_to", Date),
    column("value", JSONB),
    column("basis_kind", Text),
    column("basis_ref", Text),
    column("attachment_id", Uuid),
    column("status", Text),
    column("created_by", Uuid),
    column("approved_by", Uuid),
    column("created_at", _UTC),
    column("revoked_by", Uuid),
    column("revoked_at", _UTC),
    column("revoke_reason", Text),
    schema="rules",
)

CALC_SNAPSHOT = table(
    "calc_snapshot",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("calculator", Text),
    column("engine_version", Text),
    column("as_of_from", Date),
    column("as_of_to", Date),
    column("package_ids", ARRAY(Uuid)),
    column("value_ids", ARRAY(Uuid)),
    column("override_ids", ARRAY(Uuid)),
    column("content", JSONB),
    column("min_confidence", Text),
    column("created_at", _UTC),
    schema="rules",
)
