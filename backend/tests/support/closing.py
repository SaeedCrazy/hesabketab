"""دادهٔ انبوه برای سنجش بستن دوره. ردیف‌ها با ابرکاربر و بی تریگر نوشته می‌شوند، با همان مقدارهایی که تریگرها می‌گذاشتند."""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from tests.support.ledger import RENT, SALES, Books

__all__ = ["bulk_vouchers"]

_VOUCHERS = """
CREATE TEMP TABLE bulk ON COMMIT DROP AS
SELECT g.n, uuidv7() AS id, uuidv7() AS number_id, first.value + g.n AS value,
       %(start)s::date + ((g.n * 7919) %% %(days)s)::integer AS on_date
  FROM generate_series(1, %(count)s) g(n),
       (SELECT coalesce(max(reference_no), 0) AS value FROM ledger.journal WHERE fiscal_year_id = %(year)s) first
"""
_NUMBERS = """
WITH s AS (SELECT id FROM core.number_series WHERE company_id = %(company)s AND doc_type = 'ledger.journal'),
     c AS (INSERT INTO core.number_counter (tenant_id, series_id, period_key, next_value)
           SELECT %(tenant)s, s.id, 'fy:' || %(year)s, (SELECT max(value) + 1 FROM bulk) FROM s
           ON CONFLICT (tenant_id, series_id, period_key) DO UPDATE SET next_value = excluded.next_value)
INSERT INTO core.number_issued (tenant_id, id, series_id, period_key, value, formatted, status, doc_type, doc_id)
SELECT %(tenant)s, b.number_id, s.id, 'fy:' || %(year)s, b.value, b.value::text, 'used', 'ledger.journal', b.id
  FROM bulk b, s
"""
_JOURNALS = """
INSERT INTO ledger.journal (tenant_id, id, company_id, fiscal_year_id, period_id, journal_date, journal_type, entry_class,
                            class_rank, status, reference_no, reference_text, number_issued_id, description, source_module,
                            source_doc_type, source_doc_id, base_currency, line_count, total_debit_base, total_credit_base)
SELECT %(tenant)s, b.id, %(company)s, %(year)s, p.id, b.on_date, 'module', 'regular', 1, 'temporary', b.value,
       b.value::text, b.number_id, 'فروش روزانه', 'sales', 'sales.invoice', b.id, 'IRR', %(lines)s, t.total, t.total
  FROM bulk b
  JOIN ledger.fiscal_period p ON p.fiscal_year_id = %(year)s AND b.on_date BETWEEN p.start_date AND p.end_date
 CROSS JOIN LATERAL (SELECT sum(i * 10 + 5) AS total FROM generate_series(1, %(lines)s / 2) i) t
"""
_LINES = """
INSERT INTO ledger.journal_line (tenant_id, journal_id, line_no, company_id, fiscal_year_id, period_id, journal_date,
                                 entry_class, account_id, currency, exchange_rate, debit_txn, credit_txn, debit_base,
                                 credit_base, description)
SELECT j.tenant_id, j.id, 2 * i - 1 + side, j.company_id, j.fiscal_year_id, j.period_id, j.journal_date, j.entry_class,
       CASE side WHEN 0 THEN %(debit)s::uuid ELSE %(credit)s::uuid END, 'IRR', 1,
       CASE side WHEN 0 THEN i * 10 + 5 ELSE 0 END, CASE side WHEN 1 THEN i * 10 + 5 ELSE 0 END,
       CASE side WHEN 0 THEN i * 10 + 5 ELSE 0 END, CASE side WHEN 1 THEN i * 10 + 5 ELSE 0 END, 'ردیف سند'
  FROM ledger.journal j JOIN bulk b ON b.id = j.id,
       generate_series(1, %(lines)s / 2) i, generate_series(0, 1) side
"""


def bulk_vouchers(books: Books, count: int, start: date, days: int, *, lines: int = 4, year: UUID | None = None) -> None:
    """`count` سند موقتِ ماژول فروش، پخش روی `days` روز از `start`، با شمارهٔ عطف پشت سر هم."""
    values: dict[str, Any] = {
        "tenant": books.tenant.id,
        "company": books.company_id,
        "year": year or books.years()[0]["id"],
        "count": count,
        "start": start,
        "days": days,
        "lines": lines,
        "debit": books.account(RENT),
        "credit": books.account(SALES),
    }
    with books.db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        for statement in (_VOUCHERS, _NUMBERS, _JOURNALS, _LINES):
            conn.execute(statement, values)
    with books.db.admin() as conn:
        conn.execute("ANALYZE ledger.journal, ledger.journal_line")
