"""ستون‌های بستن سال، تسعیر و سند تکرارشونده (برنامهٔ فاز ۱ §۱.۴)؛ DDL و نگهبان‌ها در `docs/design/sql/20_ledger.sql` است."""

from __future__ import annotations

from sqlalchemy import Date, DateTime, Integer, Numeric, SmallInteger, Text, Uuid, column, table
from sqlalchemy.dialects.postgresql import JSONB

from hesabketab.ledger.infra.tables_posting import DIMS

__all__ = ["FX_REVALUATION_RUN", "RECURRING_JOURNAL", "RECURRING_JOURNAL_LINE", "YEAR_CLOSE_RUN"]

YEAR_CLOSE_RUN = table(
    "year_close_run",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("fiscal_year_id", Uuid),
    column("next_fiscal_year_id", Uuid),
    column("status", Text),
    column("conversion_factor", Numeric),
    column("net_result_base", Numeric),
    column("pl_closing_journal_id", Uuid),
    column("re_transfer_journal_id", Uuid),
    column("balance_closing_journal_id", Uuid),
    column("opening_journal_id", Uuid),
    column("summary", JSONB),
    column("started_by", Uuid),
    column("started_at", DateTime(timezone=True)),
    column("completed_at", DateTime(timezone=True)),
    column("reverted_at", DateTime(timezone=True)),
    column("updated_at", DateTime(timezone=True)),
    column("row_version", Integer),
    schema="ledger",
)

FX_REVALUATION_RUN = table(
    "fx_revaluation_run",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("period_id", Uuid),
    column("as_of_date", Date),
    column("rate_type_id", Uuid),
    column("reversal_date", Date),
    column("status", Text),
    column("journal_id", Uuid),
    column("reversal_journal_id", Uuid),
    column("rates_snapshot", JSONB),
    column("created_by", Uuid),
    column("created_at", DateTime(timezone=True)),
    column("updated_at", DateTime(timezone=True)),
    column("row_version", Integer),
    schema="ledger",
)

RECURRING_JOURNAL = table(
    "recurring_journal",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("company_id", Uuid),
    column("code", Text),
    column("name", Text),
    column("journal_type", Text),
    column("description", Text),
    column("frequency", Text),
    column("interval_count", SmallInteger),
    column("day_rule", Text),
    column("calendar", Text),
    column("start_date", Date),
    column("end_date", Date),
    column("next_run_date", Date),
    column("max_occurrences", Integer),
    column("occurrences_done", Integer),
    column("mode", Text),
    column("status", Text),
    column("branch_id", Uuid),
    column("created_by", Uuid),
    column("created_at", DateTime(timezone=True)),
    column("updated_at", DateTime(timezone=True)),
    column("row_version", Integer),
    schema="ledger",
)

RECURRING_JOURNAL_LINE = table(
    "recurring_journal_line",
    column("tenant_id", Uuid),
    column("id", Uuid),
    column("recurring_journal_id", Uuid),
    column("company_id", Uuid),
    column("line_no", Integer),
    column("account_id", Uuid),
    column("branch_id", Uuid),
    *(column(name, Uuid) for name in DIMS),
    column("currency", Text),
    column("rate_type_id", Uuid),
    column("debit_txn", Numeric),
    column("credit_txn", Numeric),
    column("description", Text),
    schema="ledger",
)
