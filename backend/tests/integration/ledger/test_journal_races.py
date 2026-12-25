"""ابطال، برگشت و سند اصلاحی در برابر قطعی کردن دفتر و در برابر هم.

همه سال را پیش از سند و سند را پیش از شماره قفل می‌کنند. هر آزمون یک تراکنش باز را جای کار دیگر می‌گذارد و ترتیب را خودش
می‌چیند؛ با ترتیب وارونه، پایگاه داده بن‌بست می‌دید.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from tests.support.concurrency import failures, race
from tests.support.fake_module import line, request
from tests.support.ledger import Books, behind, refusal
from tests.support.vouchers import AZAR, DRAFTS, SUSPENSE, draft, drafted, journal, post, submit

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.posting import PostingResult

pytestmark = pytest.mark.db
NEXT_DAY = AZAR + timedelta(days=1)
WHY = "اشتباه در حساب"
type Session = psycopg.Connection[dict[str, Any]]


async def manual(books: Books, on: date = AZAR) -> UUID:
    saved = await drafted(books, draft(books, journal_date=on))
    assert (await submit(books, saved)).outcome == "posted"
    return saved.id


def finalizing(books: Books, conn: Session) -> Callable[[], None]:
    """قفل سال، همان گام نخست قطعی کردن؛ آنچه برمی‌گردد بقیهٔ کار و commit است."""
    year = books.years()[0]["id"]
    conn.execute("UPDATE ledger.fiscal_year SET opening_state = 'not_required' WHERE id = %s", (year,))
    conn.execute("SELECT 1 FROM ledger.fiscal_year WHERE id = %s FOR UPDATE", (year,))

    def rest() -> None:
        conn.execute("SELECT ledger.finalize_through(%s, %s)", (year, AZAR))
        conn.commit()

    return rest


@pytest.mark.inv("INV-LED-24", "INV-LED-21")
async def test_inv_led_24_a_void_behind_a_running_finalization(books: Books) -> None:
    """ابطالی که پشت قطعی کردن مانده سند را قطعی‌شده می‌بیند و رد می‌شود؛ هیچ‌کدام قربانی بن‌بست نمی‌شود."""
    original = await manual(books)

    async def void() -> ProblemError | None:
        async with books.write() as uow:
            return await refusal(uow, DRAFTS.void(uow, original, reason=WHY))

    conn = books.open_session()
    try:
        refused = await behind(books, void(), finalizing(books, conn))
    finally:
        conn.close()
    assert refused is not None
    assert (refused.code, refused.params) == (ErrorCode.LEDGER_JOURNAL_VOID_NOT_ALLOWED, {"reason": "permanent"})
    assert journal(books, original)["status"] == "permanent"


@pytest.mark.inv("INV-LED-25", "INV-LED-21")
async def test_inv_led_25_a_reversal_behind_a_running_finalization(books: Books) -> None:
    """سند قطعی برمی‌گردد، پس برگشت پس از پایان قطعی کردن انجام می‌شود."""
    original = await manual(books)

    async def reverse() -> PostingResult:
        async with books.write() as uow:
            return await DRAFTS.reverse(uow, original, on=NEXT_DAY)

    conn = books.open_session()
    try:
        result = await behind(books, reverse(), finalizing(books, conn))
    finally:
        conn.close()
    assert journal(books, original)["status"] == "permanent"
    assert journal(books, result.journal_id)["reversal_of_journal_id"] == original


@pytest.mark.inv("INV-LED-24", "INV-LED-40")
async def test_inv_led_24_an_adjustment_behind_a_running_void(books: Books) -> None:
    """سندی که به سند در حال ابطال ارجاع می‌دهد پیش از گرفتن شماره پشت آن می‌ماند، نه با شماره در دست."""
    original = await manual(books)
    entries = [line(books.account(SUSPENSE), debit=5), line(books.account("7205"), credit=5)]
    adjusting = request(books.company_id, AZAR, entries, adjusts_journal_id=original)
    year, void_id = books.years()[0]["id"], uuid4()
    conn = books.open_session()

    def rest() -> None:
        issued = conn.execute(
            "SELECT n.* FROM core.number_series s, LATERAL core.number_next(s.id, %s, '{seq}', 'ledger.journal', %s) n"
            " WHERE s.company_id = %s AND s.doc_type = 'ledger.journal'",
            (f"fy:{year}", void_id, books.company_id),
        ).fetchone()
        assert issued is not None
        conn.execute(
            "SELECT ledger.void_journal(%s, %s, %s, %s, %s, p_number_issued_id => %s)",
            (original, void_id, issued["value"], issued["formatted"], WHY, issued["number_id"]),
        )
        conn.commit()

    try:
        conn.execute("SELECT 1 FROM ledger.journal WHERE id = %s FOR UPDATE", (original,))
        result = await behind(books, post(books, adjusting), rest)
    finally:
        conn.close()
    assert (journal(books, void_id)["reference_no"], result.reference_no) == (2, 3)


@pytest.mark.inv("INV-LED-24", "INV-LED-25", "INV-LED-40")
async def test_inv_led_24_everything_at_once_without_a_deadlock(books: Books) -> None:
    """ابطال، برگشت، سند اصلاحی و قطعی کردن روی همان سندها: فقط پاسخ‌های خوانا، و شماره‌های پشت سر هم."""
    originals = [await manual(books) for _ in range(6)]
    entries = [line(books.account(SUSPENSE), debit=5), line(books.account("7205"), credit=5)]

    async def act(index: int) -> PostingResult:
        original = originals[index % 6]
        async with books.write() as uow:
            if index < 6:
                return await DRAFTS.void(uow, original, reason=WHY)
            if index < 12:
                return await DRAFTS.reverse(uow, original, on=NEXT_DAY)
        return await post(books, request(books.company_id, NEXT_DAY, entries, adjusts_journal_id=original))

    results = await race(18, act)
    assert all(isinstance(error, ProblemError) for error in failures(results)), failures(results)
    assert len([result for result in results[12:] if isinstance(result, PostingResult)]) == 6
    numbers = books.rows(
        "SELECT reference_no FROM ledger.journal WHERE company_id = %s ORDER BY reference_no", books.company_id
    )
    assert [row["reference_no"] for row in numbers] == list(range(1, 19))
