"""ستون‌هایی که گزارش‌ها، دفاتر الکترونیکی و راستی‌آزمایی می‌خوانند (برنامهٔ فاز ۱ §۱.۴)؛ DDL در `20_ledger.sql` است.

`balance_bucket` فقط خواندنی است: تریگر سند و دو تابع بازبینی‌شده آن را می‌نویسند.
"""

from __future__ import annotations

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    Text,
    Uuid,
    column,
    table,
)
from sqlalchemy.dialects.postgresql import JSONB

from hesabketab.ledger.infra.tables_posting import DIMS

__all__ = [
    "BUCKET",
    "ELEDGER",
    "INTEGRITY_RUN",
    "ROW_MAP",
    "TEMPLATE",
    "TEMPLATE_ROW",
]

BUCKET = table(
    "balance_bucket",
    column("tenant_id", Uuid),
    column("company_id", Uuid),
    column("fiscal_year_id", Uuid),
    column("period_id", Uuid),
    column("account_id", Uuid),
    column("entry_class", Text),
    column("branch_id", Uuid),
    *(column(name, Uuid) for name in DIMS),
    column("currency", Text),
    column("debit_base", Numeric),
    column("credit_base", Numeric),
    column("debit_txn", Numeric),
    column("credit_txn", Numeric),
    column("is_compacted", Boolean),
    schema="ledger",
)

TEMPLATE = table(
    "report_template",
    column("code", Text),
    column("version", Integer),
    column("kind", Text),
    column("name_fa", Text),
    column("standard_ref", Text),
    column("confidence", Text),
    column("status", Text),
    schema="ledger",
)

TEMPLATE_ROW = table(
    "report_template_row",
    column("template_code", Text),
    column("template_version", Integer),
    column("row_code", Text),
    column("sort_order", Integer),
    column("indent", SmallInteger),
    column("label_fa", Text),
    column("row_type", Text),
    column("balance_basis", Text),
    column("is_check_row", Boolean),
    schema="ledger",
)

ROW_MAP = table(
    "report_account_map",
    column("tenant_id", Uuid),
    column("company_id", Uuid),
    column("template_code", Text),
    column("template_version", Integer),
    column("row_code", Text),
    column("account_id", Uuid),
    schema="ledger",
)

ELEDGER = table(
    "eledger_export",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("fiscal_year_id", Uuid),
    column("from_date", Date),
    column("to_date", Date),
    column("format_rule_key", Text),
    column("format_version", Text),
    column("status", Text),
    column("row_count", Integer),
    column("total_debit", Numeric),
    column("total_credit", Numeric),
    column("file_attachment_id", Uuid),
    column("file_sha256", LargeBinary),
    column("generated_by", Uuid),
    column("generated_at", DateTime(timezone=True)),
    column("submitted_at", DateTime(timezone=True)),
    column("submission_ref", Text),
    column("row_version", Integer),
    schema="ledger",
)

INTEGRITY_RUN = table(
    "integrity_run",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("fiscal_year_id", Uuid),
    column("check_code", Text),
    column("status", Text),
    column("violations", Integer),
    column("details", JSONB),
    column("started_at", DateTime(timezone=True)),
    column("finished_at", DateTime(timezone=True)),
    schema="ledger",
)
