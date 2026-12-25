"""سرعت قطعی کردن (برنامهٔ فاز ۱، S11). فقط با نام بردن اجرا می‌شود:

    uv run pytest backend/tests/perf/ledger/bench_finalize_month_30k.py -q
"""

from __future__ import annotations

from datetime import timedelta
from time import perf_counter

import pytest
from tests.support.closing import bulk_vouchers
from tests.support.ledger import NOWRUZ_1405, Books

pytestmark = [pytest.mark.db, pytest.mark.serial]
MONTH = 31


def _finalize(books: Books, count: int, month: int) -> float:
    start = NOWRUZ_1405 + timedelta(days=MONTH * month)
    bulk_vouchers(books, count, start, MONTH)
    year = books.years()[0]["id"]
    with books.session() as conn:
        conn.execute("UPDATE ledger.fiscal_year SET opening_state = 'not_required' WHERE id = %s", (year,))
        began = perf_counter()
        done = conn.execute(
            "SELECT ledger.finalize_through(%s, %s) AS n", (year, start + timedelta(days=MONTH - 1))
        ).fetchone()
        conn.commit()
    took = perf_counter() - began
    assert done is not None
    assert done["n"] == count
    return took


def test_measure(books: Books, capsys: pytest.CaptureFixture[str]) -> None:
    for month, count in enumerate((2000, 8000, 30000)):
        took = _finalize(books, count, month)
        with capsys.disabled():
            print(f"\n{count}: {took:.2f}s")
