"""درخت و جست‌وجوی حساب با ۵٬۰۰۰ حساب؛ رقم اندازه‌گیری‌شده در `--junitxml` می‌ماند."""

from __future__ import annotations

from collections.abc import Callable
from statistics import median
from time import perf_counter

import pytest
from tests.support.http import EdgeUnderTest
from tests.support.ledger import Books

pytestmark = [pytest.mark.db, pytest.mark.serial]
API = "/api/v1/ledger"
ACCOUNTS = 5_000
ROUNDS = 15
TREE_MS, SEARCH_MS = 500.0, 150.0  # میانه، کل مسیر HTTP با مجوزسنجی؛ هدف محصول برای نمایش صفحه یک ثانیه است


def fill(books: Books, accounts: int) -> None:
    """شرکتی با کدینگ بزرگ: زیر هر حساب کل، برگ‌های چهاررقمی تا رسیدن به عدد خواسته."""
    with books.db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            """
            INSERT INTO ledger.account (tenant_id, company_id, parent_id, level, code, name, kind, account_type, nature)
            SELECT p.tenant_id, p.company_id, p.id, p.level + 1, p.code || lpad((1000 + n)::text, 4, '0'),
                   'تفصیل ' || p.name || ' ' || n, 'posting', p.account_type, p.nature
              FROM ledger.account p CROSS JOIN generate_series(1, 400) n
             WHERE p.company_id = %(company)s AND p.level = 2
             ORDER BY n, p.code
             LIMIT %(accounts)s - (SELECT count(*) FROM ledger.account WHERE company_id = %(company)s)
            """,
            {"company": books.company_id, "accounts": accounts},
        )
        conn.execute("ANALYZE ledger.account")


async def test_the_tree_of_a_large_chart_is_fast(
    books: Books, edge: EdgeUnderTest, record_testsuite_property: Callable[[str, object], None]
) -> None:
    fill(books, ACCOUNTS)
    owner = await edge.client(books.tenant.owner)
    root = f"{API}/companies/{books.company_id}/accounts"
    budgets: dict[str, tuple[str, dict[str, str], float]] = {
        "tree": (f"{root}/tree", {}, TREE_MS),
        "search": (root, {"q": "اجاره"}, SEARCH_MS),
        "page": (root, {"limit": "50"}, SEARCH_MS),
    }
    slow = {}
    for name, (path, params, budget) in budgets.items():
        took, sizes = [], set()
        for _ in range(ROUNDS):
            start = perf_counter()
            answer = await owner.get(path, params=params)
            took.append((perf_counter() - start) * 1000)
            assert answer.status_code == 200, answer.text
            sizes.add(len(answer.content) // 1024)
            assert name != "tree" or len(answer.json()["accounts"]) == ACCOUNTS
        middle = median(took)
        record_testsuite_property(
            f"accounts_5000_{name}", f"median {middle:.0f} ms, worst {max(took):.0f} ms, {sizes} KiB"
        )
        if middle > budget:
            slow[name] = middle
    assert not slow
