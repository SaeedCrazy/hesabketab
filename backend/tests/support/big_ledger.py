"""دفتر بزرگ برای اندازه‌گیری: یک سال یک کسب‌وکار پرفروش با میلیون‌ها سطر، ساخته با SQL و بی گذشتن از تریگرها.

داده از شمارهٔ سند ساخته می‌شود، پس هر اجرا همان دفتر را می‌دهد. شکل آن شبیه یک فروشگاه زنجیره‌ای است:
هر سند پنج سطر دارد (فروش نسیه به یکی از چند هزار مشتری، درآمد، مالیات، بهای تمام‌شده و موجودی)، در چند شعبه و مرکز
هزینه، و از هر چهارصد سند یکی باطل شده است. سطل‌های مانده با همان تابع محصول از سطرها ساخته می‌شوند، یعنی حالت پس از
فشرده‌سازی.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import psycopg
from psycopg import sql
from tests.support.ledger import Books

__all__ = ["BigLedger", "fill_big_ledger"]

LINES: Final = 5
_VOID_EVERY: Final = 400
_BATCH: Final = 400_000
# حساب‌هایی که همیشه یک کار دارند، و گروه‌هایی که سندها میانشان پخش می‌شوند
_RECEIVABLE, _VAT, _STOCK = "1201", "3202", "1401"
_REVENUE: Final = ("6101", "6102", "6105")
_COST: Final = ("7101", "7103", "7105", "7201", "7202", "7203", "7206", "7207", "7208", "7212")


@dataclass(frozen=True, slots=True)
class BigLedger:
    vouchers: int
    lines: int
    buckets: int
    receivable: UUID  # حسابی که در هر سند یک سطر دارد
    party: UUID  # یکی از مشتری‌ها


# مبلغ هر سند ۱۱ واحد فروش با مالیات و ۶ واحد بها است: ۱۰ درآمد، ۱ مالیات، ۶ بها در برابر ۶ موجودی.
# سند باطل و آینه‌اش شمارهٔ مبنای یکسان دارند و سطرهایشان وارونهٔ هم‌اند
_VOUCHERS: Final = """
WITH made AS (
  INSERT INTO ledger.journal (tenant_id, id, company_id, fiscal_year_id, period_id, branch_id, journal_date,
                              journal_type, entry_class, class_rank, status, reference_no, reference_text,
                              description, source_module,
                              source_event, base_currency, line_count, total_debit_base, total_credit_base,
                              void_of_journal_id, void_reason)
  SELECT %(tenant)s, pg_temp.big_id(n.no + m.shift), %(company)s, %(year)s, p.id,
         b.ids[1 + n.no / 3 %% cardinality(b.ids)], n.on_date,
         CASE WHEN m.shift > 0 THEN 'void' ELSE 'manual' END, 'regular', 1,
         CASE WHEN n.no %% %(void_every)s = 0 THEN 'voided' ELSE 'temporary' END, n.no + m.shift, 'big', 'فروش روز',
         'ledger', 'post', 'IRR', 5, n.amount * 17, n.amount * 17, CASE WHEN m.shift > 0 THEN pg_temp.big_id(n.no) END,
         CASE WHEN n.no %% %(void_every)s = 0 THEN 'اشتباه در ثبت' END
    FROM pg_temp.big_voucher n
   CROSS JOIN LATERAL (SELECT 0 AS shift UNION ALL SELECT %(vouchers)s WHERE n.no %% %(void_every)s = 0) m
   CROSS JOIN pg_temp.big_pool b
    JOIN ledger.fiscal_period p ON p.fiscal_year_id = %(year)s AND n.on_date BETWEEN p.start_date AND p.end_date
   WHERE n.no BETWEEN %(first)s AND %(last)s
  RETURNING id, tenant_id, company_id, fiscal_year_id, period_id, journal_date, branch_id, void_of_journal_id,
            reference_no - CASE WHEN void_of_journal_id IS NULL THEN 0 ELSE %(vouchers)s END AS no,
            total_debit_base / 17 AS unit
)
INSERT INTO ledger.journal_line (tenant_id, journal_id, line_no, company_id, fiscal_year_id, period_id, journal_date,
                                 entry_class, account_id, branch_id, dim1_id, dim2_id, currency, exchange_rate,
                                 debit_txn, credit_txn, debit_base, credit_base)
SELECT j.tenant_id, j.id, l.line_no, j.company_id, j.fiscal_year_id, j.period_id, j.journal_date, 'regular',
       l.account_id, j.branch_id, l.party, l.centre, 'IRR', 1, s.debit, s.credit, s.debit, s.credit
  FROM made j
 CROSS JOIN pg_temp.big_pool c
 CROSS JOIN LATERAL (VALUES
        (1, c.receivable, c.parties[1 + j.no %% cardinality(c.parties)], NULL::uuid, 11, 0),
        (2, c.revenue[1 + j.no %% cardinality(c.revenue)], NULL, c.centres[1 + j.no %% cardinality(c.centres)], 0, 10),
        (3, c.vat, NULL, NULL, 0, 1),
        (4, c.cost[1 + j.no %% cardinality(c.cost)], NULL, c.centres[1 + j.no %% cardinality(c.centres)], 6, 0),
        (5, c.stock, NULL, NULL, 0, 6)) AS l(line_no, account_id, party, centre, dr, cr)
 CROSS JOIN LATERAL (SELECT j.unit * CASE WHEN j.void_of_journal_id IS NULL THEN l.dr ELSE l.cr END AS debit,
                            j.unit * CASE WHEN j.void_of_journal_id IS NULL THEN l.cr ELSE l.dr END AS credit) s"""


def fill_big_ledger(
    books: Books, *, lines: int, parties: int = 5000, centres: int = 12, branches: int = 4
) -> BigLedger:
    """دست‌کم `lines` سطر در نخستین سال مالی شرکت. شاخص‌ها پس از درج ساخته می‌شوند تا کار چند دقیقه بیشتر نشود."""
    vouchers = -(-lines // LINES)
    year = books.years()[0]
    values: dict[str, Any] = {
        "tenant": books.tenant.id, "company": books.company_id, "year": year["id"], "vouchers": vouchers,
        "void_every": _VOID_EVERY,
    }  # fmt: skip
    receivable = books.account(_RECEIVABLE)
    with psycopg.connect(books.db.admin_dsn, autocommit=True) as conn:
        conn.execute("SET session_replication_role = replica")  # نه تریگر، نه کلید خارجی: فقط داده
        conn.execute("SET synchronous_commit = off")
        conn.execute("SET maintenance_work_mem = '512MB'")
        _pools(conn, books, year, vouchers, parties=parties, centres=centres, branches=branches)
        indexes = _drop_indexes(conn, "journal_line")
        for first in range(1, vouchers + 1, _BATCH):
            span = {"first": first, "last": min(first + _BATCH - 1, vouchers)}
            conn.execute(_VOUCHERS, values | span)
        for definition in indexes:
            conn.execute(definition)
        conn.execute("VACUUM (ANALYZE) ledger.journal, ledger.journal_line")
        row = conn.execute(
            "SELECT count(*) FROM ledger.journal_line WHERE tenant_id = %s", (books.tenant.id,)
        ).fetchone()
    assert row is not None
    with books.session() as own:
        own.execute("SET LOCAL statement_timeout = 0")
        built = own.execute(
            "SELECT ledger.rebuild_balance_buckets(%s, %s) AS n", (books.company_id, year["id"])
        ).fetchone()
    assert built is not None
    with psycopg.connect(books.db.admin_dsn, autocommit=True) as conn:
        conn.execute("VACUUM (ANALYZE) ledger.balance_bucket")
    [party] = books.rows("SELECT id FROM ledger.dimension_value WHERE tenant_id = %s AND code = 'P7'", books.tenant.id)
    return BigLedger(vouchers, int(row[0]), int(built["n"]), receivable, party["id"])


def _pools(
    conn: psycopg.Connection[Any],
    books: Books,
    year: dict[str, Any],
    vouchers: int,
    *,
    parties: int,
    centres: int,
    branches: int,
) -> None:
    tenant = books.tenant.id
    for kind, letter, size in (("party", "P", parties), ("cost_center", "C", centres)):
        conn.execute(
            "INSERT INTO ledger.dimension_value (tenant_id, dimension_type_id, slot, code, name)"
            " SELECT %s, t.id, t.slot, %s || n, 'مقدار ' || n FROM ledger.dimension_type t, generate_series(1, %s) n"
            "  WHERE t.tenant_id = %s AND t.code = %s",
            (tenant, letter, size, tenant, kind),
        )
    conn.execute(
        "INSERT INTO core.branch (tenant_id, company_id, code, name)"
        " SELECT %s, %s, 'big' || n, 'شعبهٔ ' || n FROM generate_series(1, %s) n",
        (tenant, books.company_id, branches - 1),
    )
    conn.execute(
        "CREATE FUNCTION pg_temp.big_id(n bigint) RETURNS uuid LANGUAGE sql IMMUTABLE AS"
        " $$ SELECT ('0b160000-0000-7000-8000-' || lpad(to_hex(n), 12, '0'))::uuid $$"
    )
    conn.execute(
        "CREATE TEMP TABLE big_pool AS"
        " SELECT (SELECT array_agg(id ORDER BY code) FROM core.branch WHERE company_id = %s) AS ids,"
        " %s::uuid AS receivable, %s::uuid AS vat, %s::uuid AS stock,"
        " %s::uuid[] AS revenue, %s::uuid[] AS cost,"
        " (SELECT array_agg(id ORDER BY code) FROM ledger.dimension_value"
        "   WHERE tenant_id = %s AND code ~ '^P[0-9]+$') AS parties,"
        " (SELECT array_agg(id ORDER BY code) FROM ledger.dimension_value"
        "   WHERE tenant_id = %s AND code ~ '^C[0-9]+$') AS centres",
        (books.company_id, *(books.account(code) for code in (_RECEIVABLE, _VAT, _STOCK)),
         [books.account(c) for c in _REVENUE], [books.account(c) for c in _COST], tenant, tenant),
    )  # fmt: skip
    # سندها به ترتیب تاریخ شماره می‌گیرند و در همهٔ روزهای سال پخش‌اند
    conn.execute(
        "CREATE TEMP TABLE big_voucher AS SELECT n::bigint AS no, %s::date + ((n - 1) * %s / %s)::int AS on_date,"
        " (1000 + (n * 7919) %% 90000) * 10::numeric AS amount FROM generate_series(1, %s::bigint) n",
        (year["start_date"], (year["end_date"] - year["start_date"]).days + 1, vouchers, vouchers),
    )
    conn.execute("CREATE UNIQUE INDEX ON pg_temp.big_voucher (no)")
    conn.execute("ANALYZE pg_temp.big_voucher")


def _drop_indexes(conn: psycopg.Connection[Any], table: str) -> list[sql.SQL]:
    """شاخص‌هایی که قیدی به آن‌ها بسته نیست؛ تعریفشان برمی‌گردد تا پس از درج دوباره ساخته شوند."""
    found = conn.execute(
        "SELECT i.indexrelid::regclass::text, pg_get_indexdef(i.indexrelid) FROM pg_index i"
        " WHERE i.indrelid = ('ledger.' || %s)::regclass"
        "   AND NOT EXISTS (SELECT FROM pg_constraint c WHERE c.conindid = i.indexrelid)",
        (table,),
    ).fetchall()
    for name, _ in found:
        conn.execute(sql.SQL("DROP INDEX {}").format(sql.SQL(name)))
    return [sql.SQL(definition) for _, definition in found]
