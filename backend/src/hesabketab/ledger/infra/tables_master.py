"""ستون‌های دادهٔ پایهٔ دفتر کل که کد می‌خواند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `docs/design/sql/20_ledger.sql` است.

`name_search` ستون مولد است و `slot` مقدار بُعد را تریگر از نوعش می‌گذارد؛ هیچ‌کدام نوشته نمی‌شوند. از `journal_line` و
`balance_bucket` فقط «آیا این حساب سند یا ماندهٔ ارزی دارد» پرسیده می‌شود.
"""

from __future__ import annotations

from sqlalchemy import Boolean, Date, DateTime, Integer, Numeric, SmallInteger, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

__all__ = [
    "ACCOUNT",
    "ACCOUNT_DIMENSION_RULE",
    "BALANCE_BUCKET",
    "COA_EXTENSION_APPLIED",
    "COA_LEVEL",
    "COA_TEMPLATE",
    "COA_TEMPLATE_ACCOUNT",
    "COA_TEMPLATE_POSTING_RULE",
    "COMPANY_CONFIG",
    "DIMENSION_TYPE",
    "DIMENSION_VALUE",
    "ELEDGER_EXPORT",
    "EXCHANGE_RATE",
    "FISCAL_PERIOD",
    "FISCAL_YEAR",
    "JOURNAL_LINE",
    "PERIOD_MODULE_LOCK",
    "PERIOD_STATUS_EVENT",
    "POSTING_KEY",
    "POSTING_RULE",
    "RATE_TYPE",
    "REPORT_ACCOUNT_MAP",
    "REPORT_TEMPLATE",
    "REPORT_TEMPLATE_ROW",
    "SUBLEDGER_SOURCE",
]

COA_TEMPLATE = table(
    "coa_template",
    column("code", Text),
    column("version", Integer),
    column("industry_pack", Text),
    column("extends_code", Text),
    column("extends_version", Integer),
    column("name_fa", Text),
    column("status", Text),
    column("code_mode", Text),
    column("levels", JSONB),
    column("source", Text),
    column("confidence", Text),
    schema="ledger",
)

COA_TEMPLATE_POSTING_RULE = table(
    "coa_template_posting_rule",
    column("template_code", Text),
    column("template_version", Integer),
    column("posting_key", Text),
    column("account_code", Text),
    column("conditions", JSONB),
    column("priority", Integer),
    schema="ledger",
)

COA_TEMPLATE_ACCOUNT = table(
    "coa_template_account",
    column("template_code", Text),
    column("template_version", Integer),
    column("code", Text),
    column("name_fa", Text),
    schema="ledger",
)

COA_LEVEL = table(
    "coa_level",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("level_no", SmallInteger),
    column("name_fa", Text),
    column("segment_length", SmallInteger),
    schema="ledger",
)

COA_EXTENSION_APPLIED = table(
    "coa_extension_applied",
    column("tenant_id", Uuid),
    column("company_id", Uuid),
    column("template_code", Text),
    column("template_version", Integer),
    column("accounts_added", Integer),
    column("rules_added", Integer),
    column("applied_at", DateTime(timezone=True)),
    schema="ledger",
)

COMPANY_CONFIG = table(
    "company_config",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("code_mode", Text),
    column("legal_book_level", SmallInteger),
    column("eledger_kol_level", SmallInteger),
    column("eledger_moein_level", SmallInteger),
    column("eledger_detail_source", Text),
    column("default_rate_type_id", Uuid),
    column("fx_rounding_mode", Text),
    column("require_review_before_finalize", Boolean),
    column("coa_template_code", Text),
    column("coa_template_version", Integer),
    column("mapped_modules", ARRAY(Text)),
    column("row_version", Integer),
    schema="ledger",
)

ACCOUNT = table(
    "account",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("parent_id", Uuid),
    column("level", SmallInteger),
    column("code", Text),
    column("name", Text),
    column("name_en", Text),
    column("name_search", Text),
    column("kind", Text),
    column("account_type", Text),
    column("nature", Text),
    column("role", Text),
    column("tags", ARRAY(Text)),
    column("posting_policy", Text),
    column("allowed_source_modules", ARRAY(Text)),
    column("subledger_kind", Text),
    column("currency_policy", Text),
    column("fixed_currency", Text),
    column("revalue_fx", Boolean),
    column("branch_rule", Text),
    column("is_active", Boolean),
    column("legacy_code", Text),
    column("legacy_path", Text),
    column("legacy_system", Text),
    column("description", Text),
    column("row_version", Integer),
    schema="ledger",
)

ACCOUNT_DIMENSION_RULE = table(
    "account_dimension_rule",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("account_id", Uuid),
    column("dimension_type_id", Uuid),
    column("requirement", Text),
    schema="ledger",
)

DIMENSION_TYPE = table(
    "dimension_type",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("code", Text),
    column("name", Text),
    column("slot", SmallInteger),
    column("kind", Text),
    column("owner_module", Text),
    column("is_hierarchical", Boolean),
    column("is_active", Boolean),
    column("sort_order", Integer),
    column("row_version", Integer),
    schema="ledger",
)

DIMENSION_VALUE = table(
    "dimension_value",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("dimension_type_id", Uuid),
    column("slot", SmallInteger),
    column("code", Text),
    column("name", Text),
    column("name_search", Text),
    column("parent_id", Uuid),
    column("company_id", Uuid),
    column("is_group", Boolean),
    column("is_active", Boolean),
    column("source_module", Text),
    column("source_entity_id", Uuid),
    column("legacy_code", Text),
    column("merged_into_id", Uuid),
    column("row_version", Integer),
    schema="ledger",
)

POSTING_KEY = table(
    "posting_key",
    column("key", Text),
    column("owner_module", Text),
    column("expected_account_types", ARRAY(Text)),
    column("is_required", Boolean),
    column("name_fa", Text),
    column("introduced_in", Text),
    schema="ledger",
)

POSTING_RULE = table(
    "posting_rule",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("posting_key", Text),
    column("priority", Integer),
    column("conditions", JSONB),
    column("account_id", Uuid),
    column("dimension_defaults", JSONB),
    column("valid_from", Date),
    column("valid_to", Date),
    column("is_active", Boolean),
    column("note", Text),
    column("row_version", Integer),
    schema="ledger",
)

FISCAL_YEAR = table(
    "fiscal_year",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("code", Text),
    column("name", Text),
    column("start_date", Date),
    column("end_date", Date),
    column("status", Text),
    column("base_currency", Text),
    column("previous_year_id", Uuid),
    column("opening_state", Text),
    column("finalized_through", Date),
    column("books_registration_code", Text),
    column("status_reason", Text),
    column("created_at", DateTime(timezone=True)),
    column("row_version", Integer),
    schema="ledger",
)

FISCAL_PERIOD = table(
    "fiscal_period",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("fiscal_year_id", Uuid),
    column("period_no", SmallInteger),
    column("name", Text),
    column("start_date", Date),
    column("end_date", Date),
    column("status", Text),
    column("status_reason", Text),
    column("status_approval_ref", Uuid),
    column("status_changed_at", DateTime(timezone=True)),
    column("status_changed_by", Uuid),
    column("row_version", Integer),
    schema="ledger",
)

PERIOD_STATUS_EVENT = table(
    "period_status_event",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("period_id", Uuid),
    column("from_status", Text),
    column("to_status", Text),
    column("reason", Text),
    column("approval_ref", Uuid),
    column("actor_user_id", Uuid),
    column("occurred_at", DateTime(timezone=True)),
    schema="ledger",
)

PERIOD_MODULE_LOCK = table(
    "period_module_lock",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("period_id", Uuid),
    column("module", Text),
    column("reason", Text),
    column("locked_by", Uuid),
    column("locked_at", DateTime(timezone=True)),
    schema="ledger",
)

RATE_TYPE = table(
    "rate_type",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("code", Text),
    column("name", Text),
    column("is_default", Boolean),
    column("max_staleness_days", SmallInteger),
    column("is_active", Boolean),
    column("row_version", Integer),
    schema="ledger",
)

EXCHANGE_RATE = table(
    "exchange_rate",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("rate_type_id", Uuid),
    column("currency", Text),
    column("base_currency", Text),
    column("rate_date", Date),
    column("rate", Numeric),
    column("source", Text),
    column("entered_by", Uuid),
    column("row_version", Integer),
    schema="ledger",
)

JOURNAL_LINE = table(
    "journal_line",
    column("tenant_id", Uuid),
    column("company_id", Uuid),
    column("account_id", Uuid),
    column("journal_date", Date),
    column("fiscal_year_id", Uuid),
    column("currency", Text),
    schema="ledger",
)

BALANCE_BUCKET = table(
    "balance_bucket",
    column("tenant_id", Uuid),
    column("company_id", Uuid),
    column("fiscal_year_id", Uuid),
    column("account_id", Uuid),
    column("currency", Text),
    column("debit_base", Numeric),
    column("credit_base", Numeric),
    column("debit_txn", Numeric),
    column("credit_txn", Numeric),
    schema="ledger",
)

SUBLEDGER_SOURCE = table(
    "subledger_source",
    column("subledger_kind", Text),
    column("owner_module", Text),
    column("dim_slot", SmallInteger),
    schema="ledger",
)

REPORT_TEMPLATE = table(
    "report_template",
    column("code", Text),
    column("version", Integer),
    column("status", Text),
    schema="ledger",
)

REPORT_TEMPLATE_ROW = table(
    "report_template_row",
    column("template_code", Text),
    column("template_version", Integer),
    column("row_code", Text),
    column("sort_order", Integer),
    column("label_fa", Text),
    column("row_type", Text),
    column("selector", JSONB),
    column("balance_basis", Text),
    schema="ledger",
)

REPORT_ACCOUNT_MAP = table(
    "report_account_map",
    column("tenant_id", Uuid),
    column("company_id", Uuid),
    column("template_code", Text),
    column("template_version", Integer),
    column("row_code", Text),
    column("account_id", Uuid),
    schema="ledger",
)

ELEDGER_EXPORT = table(
    "eledger_export",
    column("tenant_id", Uuid),
    column("company_id", Uuid),
    schema="ledger",
)
