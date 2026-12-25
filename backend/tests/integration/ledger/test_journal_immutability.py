"""سند ثبت‌شده عوض و حذف نمی‌شود، از هیچ راهی (INV-LED-08)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from uuid import UUID

import psycopg
import pytest
from tests.support.ledger import Books, refusal
from tests.support.vouchers import DRAFTS, as_update, count, denied, draft, drafted, journal, lines, submit

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.db_errors import map_db_error
from hesabketab.kernel.http.errors import ErrorCode

pytestmark = pytest.mark.db


async def posted(books: Books) -> UUID:
    saved = await drafted(books)
    assert (await submit(books, saved)).outcome == "posted"
    return saved.id


@pytest.mark.inv("INV-LED-08")
async def test_inv_led_08_a_posted_draft_is_no_longer_a_draft(books: Books) -> None:
    """ویرایش، حذف و ارسال دوبارهٔ سند ثبت‌شده ۴۰۹ با شمارهٔ همان سند است."""
    journal_id = await posted(books)
    before = journal(books, journal_id), lines(books, journal_id)
    tries: list[Callable[[UnitOfWork], Awaitable[object]]] = [
        lambda uow: DRAFTS.update_draft(uow, journal_id, as_update(draft(books, amount=1)), 1),
        lambda uow: DRAFTS.discard_draft(uow, journal_id, 1),
        lambda uow: DRAFTS.submit(uow, journal_id, 1),
    ]
    for attempt in tries:
        async with books.write() as uow:
            refused = await refusal(uow, attempt(uow))
        assert refused is not None
        assert (refused.code, refused.params) == (ErrorCode.LEDGER_JOURNAL_ALREADY_POSTED, {"reference": "1"})
    assert (journal(books, journal_id), lines(books, journal_id)) == before


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE ledger.journal SET description = 'x' WHERE id = %s",
        "UPDATE ledger.journal SET journal_date = journal_date + 1 WHERE id = %s",
        "UPDATE ledger.journal SET reference_no = 99 WHERE id = %s",
        "UPDATE ledger.journal SET total_debit_base = 1 WHERE id = %s",
        "DELETE FROM ledger.journal WHERE id = %s",
        "UPDATE ledger.journal_line SET debit_base = debit_base + 1 WHERE journal_id = %s",
        "UPDATE ledger.journal_line SET account_id = account_id WHERE journal_id = %s",
        "DELETE FROM ledger.journal_line WHERE journal_id = %s",
    ],
)
@pytest.mark.inv("INV-LED-08")
async def test_inv_led_08_the_application_role_cannot_rewrite_history(books: Books, statement: str) -> None:
    journal_id = await posted(books)
    before = journal(books, journal_id), lines(books, journal_id)
    assert isinstance(denied(books, (statement, (journal_id,))), psycopg.errors.InsufficientPrivilege)
    assert (journal(books, journal_id), lines(books, journal_id)) == before


@pytest.mark.inv("INV-LED-08")
async def test_inv_led_08_a_line_is_not_added_later(books: Books) -> None:
    """سطر تازه برای سند ثبت‌شده، حتی اگر دو سطر تراز باشد، پذیرفته نمی‌شود."""
    journal_id = await posted(books)
    insert = (
        "INSERT INTO ledger.journal_line (tenant_id, journal_id, line_no, account_id, currency, exchange_rate,"
        " debit_txn, credit_txn, debit_base, credit_base, line_kind)"
        " VALUES (%s, %s, %s, %s, 'IRR', 1, %s, %s, %s, %s, 'normal')"
    )
    account = books.account("1305")
    pair = [
        (insert, (books.tenant.id, journal_id, number, account, debit, credit, debit, credit))
        for number, (debit, credit) in enumerate(((5, 0), (0, 5)), start=3)
    ]
    assert map_db_error(denied(books, *pair)).code is ErrorCode.LEDGER_JOURNAL_LINE_COUNT_MISMATCH
    assert len(lines(books, journal_id)) == 2
    assert count(books, "journal_line") == 2
