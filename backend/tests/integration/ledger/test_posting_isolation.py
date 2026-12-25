"""دفتر یک کسب‌وکار از دیگری جداست، در خواندن، نوشتن و ارجاع (INV-LED-38)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date

import pytest
from tests.support.clock import FrozenClock
from tests.support.database import Database
from tests.support.fake_module import line, request, value
from tests.support.ledger import Books, fields, open_books, refusal
from tests.support.tenants import SeedTenant
from tests.support.vouchers import (
    AZAR,
    DRAFTS,
    LEDGER,
    SUSPENSE,
    as_update,
    count,
    dimension,
    draft,
    drafted,
    post,
    submit,
)

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.ledger.api.journals import JournalQuery
from hesabketab.ledger.api.posting import PostingLine

pytestmark = pytest.mark.db


@pytest.fixture
async def rival(
    books: Books, db: Database, tenant_b: SeedTenant, frozen_clock: FrozenClock, monkeypatch: pytest.MonkeyPatch
) -> Books:
    return await open_books(db, tenant_b, frozen_clock, monkeypatch)


@pytest.mark.inv("INV-LED-38")
async def test_inv_led_38_references_of_another_tenant_do_not_exist(books: Books, rival: Books) -> None:
    """حساب، تفصیلی، شرکت و سند اصلاح‌شدهٔ همسایه همان پاسخ «نیست» را دارد، نه «اجازه نداری»."""
    theirs = [line(rival.account(SUSPENSE), debit=5), line(books.account("7205"), credit=5)]
    async with books.write() as uow:
        refused = await refusal(uow, LEDGER.post(uow, request(books.company_id, AZAR, theirs)))
    assert [(item.pointer, item.code) for item in fields(refused)] == [
        ("/lines/0/account/account_id", ErrorCode.LEDGER_ACCOUNT_NOT_POSTABLE.value)
    ]
    centre = value("cost_center", dimension(rival, "cost_center"))
    mixed = [line(books.account("7202"), debit=5, dimensions=(centre,)), line(books.account("7205"), credit=5)]
    async with books.write() as uow:
        refused = await refusal(uow, LEDGER.post(uow, request(books.company_id, AZAR, mixed)))
    assert fields(refused)[0].pointer == "/lines/0/dimensions/0/value_id"
    own = [line(rival.account(SUSPENSE), debit=5), line(rival.account("7205"), credit=5)]
    async with books.write() as uow:
        refused = await refusal(uow, LEDGER.post(uow, request(rival.company_id, AZAR, own)))
    assert [item.code for item in fields(refused)] == [ErrorCode.LEDGER_FISCAL_YEAR_NOT_FOUND_FOR_DATE.value]
    original = await post(rival, request(rival.company_id, AZAR, own))
    good = [line(books.account(SUSPENSE), debit=5), line(books.account("7205"), credit=5)]
    async with books.write() as uow:
        adjusted = request(books.company_id, AZAR, good, adjusts_journal_id=original.journal_id)
        refused = await refusal(uow, LEDGER.post(uow, adjusted))
    assert fields(refused)[0].pointer == "/adjusts_journal_id"
    assert count(books, "journal") == 0


@pytest.mark.inv("INV-LED-38")
async def test_inv_led_38_no_command_reaches_the_neighbour(books: Books, rival: Books) -> None:
    """همهٔ فرمان‌ها روی سند و پیش‌نویس همسایه ۴۰۴ می‌دهند و چیزی در دفتر او عوض نمی‌شود."""
    saved = await drafted(rival)
    posted = await drafted(rival)
    await submit(rival, posted)
    on = date(2026, 11, 23)
    calls: list[Callable[[UnitOfWork], Awaitable[object]]] = [
        lambda uow: DRAFTS.update_draft(uow, saved.id, as_update(draft(books)), 1),
        lambda uow: DRAFTS.discard_draft(uow, saved.id, 1),
        lambda uow: DRAFTS.submit(uow, saved.id, 1),
        lambda uow: DRAFTS.copy_to_draft(uow, posted.id),
        lambda uow: DRAFTS.mark_reviewed(uow, posted.id),
        lambda uow: DRAFTS.void(uow, posted.id, reason="اشتباه در حساب"),
        lambda uow: DRAFTS.reverse(uow, posted.id, on=on),
        lambda uow: LEDGER.void(uow, posted.id, reason="اشتباه در حساب", caller_module="ledger"),
        lambda uow: LEDGER.reverse(uow, posted.id, on=on, caller_module="ledger"),
        lambda uow: JournalQuery().get(uow, posted.id),
        lambda uow: JournalQuery().get(uow, saved.id),
    ]
    for call in calls:
        async with books.write() as uow:
            refused = await refusal(uow, call(uow))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_JOURNAL_NOT_FOUND
    assert (count(rival, "journal"), count(rival, "journal_draft"), count(books, "journal_draft")) == (1, 1, 0)


def draft_update(books: Books) -> object:
    from tests.support.vouchers import as_update

    return as_update(draft(books))


@pytest.mark.inv("INV-LED-38")
async def test_inv_led_38_the_same_source_in_two_tenants(books: Books, rival: Books) -> None:
    """شناسهٔ مبدأ یکسان در دو کسب‌وکار دو سند است و شمارهٔ هر دو یک."""
    first = request(books.company_id, AZAR, _pair(books))
    second = request(rival.company_id, AZAR, _pair(rival), source_doc_id=first.source_doc_id)
    assert [(await post(books, first)).reference_no, (await post(rival, second)).reference_no] == [1, 1]


def _pair(books: Books) -> list[PostingLine]:
    return [line(books.account(SUSPENSE), debit=5), line(books.account("7205"), credit=5)]
