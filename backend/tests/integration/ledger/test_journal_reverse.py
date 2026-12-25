"""سند معکوس: تاریخ خودش، یک بار، و نوع‌هایی که برنمی‌گردند (INV-LED-25)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from tests.support.concurrency import race
from tests.support.fake_module import SETTLE, FakeInvoice, FakeInvoiceModule
from tests.support.ledger import END_1405, NOWRUZ_1405, Books, refusal
from tests.support.vouchers import (
    AZAR,
    DRAFTS,
    LEDGER,
    READ,
    SUSPENSE,
    clerk,
    count,
    draft,
    drafted,
    journal,
    lines,
    side,
    submit,
)

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.calendar import FiscalCalendarService
from hesabketab.ledger.api.posting import PostingResult

pytestmark = pytest.mark.db
MODULE = FakeInvoiceModule()


async def manual(books: Books, amount: int = 100, **more: object) -> UUID:
    saved = await drafted(books, draft(books, amount=amount, **more))
    assert (await submit(books, saved)).outcome == "posted"
    return saved.id


async def refused(books: Books, journal_id: UUID, on: date, **more: object) -> ProblemError:
    async with books.write() as uow:
        error = await refusal(uow, DRAFTS.reverse(uow, journal_id, on=on, **more))  # type: ignore[arg-type]
    assert error is not None
    return error


@pytest.mark.inv("INV-LED-25")
async def test_inv_led_25_a_reversal_has_its_own_date(books: Books) -> None:
    """اصل دست نمی‌خورد؛ معکوسش سند تازهٔ موقتی در تاریخ خواسته‌شده است و جمع دو سند صفر."""
    original = await manual(books, 900, journal_date=NOWRUZ_1405)
    async with books.write() as uow:
        result = await DRAFTS.reverse(uow, original, on=AZAR, description="برگشت اجاره")
    first, second = journal(books, original), journal(books, result.journal_id)
    assert (first["status"], first["journal_date"]) == ("temporary", NOWRUZ_1405)
    assert (second["status"], second["journal_type"], second["journal_date"]) == ("temporary", "reversal", AZAR)
    assert (second["reversal_of_journal_id"], second["description"]) == (original, "برگشت اجاره")
    assert [(row["debit_base"], row["credit_base"]) for row in lines(books, result.journal_id)] == [(0, 900), (900, 0)]
    assert books.balance(books.account(SUSPENSE)) == 0
    [event] = books.events("ledger.journal.reversed")
    assert (event["aggregate_id"], event["payload"]["reversal_date"]) == (original, AZAR.isoformat())
    assert len(books.audits("ledger.journal.reversed", original)) == 1


@pytest.mark.inv("INV-LED-25")
async def test_inv_led_25_a_reversal_is_not_earlier_than_the_original(books: Books) -> None:
    original = await manual(books)
    error = await refused(books, original, AZAR - timedelta(days=1))
    assert (error.code, error.params) == (ErrorCode.LEDGER_JOURNAL_REVERSAL_NOT_ALLOWED, {"reason": "before_original"})
    error = await refused(books, original, END_1405 + timedelta(days=1))
    assert error.code is ErrorCode.LEDGER_FISCAL_YEAR_NOT_FOUND_FOR_DATE


@pytest.mark.inv("INV-LED-25")
async def test_inv_led_25_a_voucher_is_reversed_once(books: Books) -> None:
    """همان برگشت دوباره پاسخ بار اول است؛ با تاریخ یا شرح دیگر، سند پیش‌تر برگشته است."""
    original = await manual(books)
    async with books.write() as uow:
        first = await DRAFTS.reverse(uow, original, on=AZAR)
    async with books.write() as uow:
        again = await DRAFTS.reverse(uow, original, on=AZAR)
    assert (again.journal_id, again.replayed) == (first.journal_id, True)
    for on, description in ((AZAR + timedelta(days=1), None), (AZAR, "شرح دیگر")):
        error = await refused(books, original, on, description=description)
        assert error.params == {"reason": "already_reversed"}
    assert count(books, "journal") == 2


@pytest.mark.inv("INV-LED-25")
async def test_inv_led_25_the_same_reversal_at_once(books: Books) -> None:
    original = await manual(books)

    async def reverse(_: int) -> PostingResult:
        async with books.write() as uow:
            return await DRAFTS.reverse(uow, original, on=AZAR)

    results = await race(6, reverse)
    assert len({result.journal_id for result in results if isinstance(result, PostingResult)}) == 1
    assert sum(1 for result in results if isinstance(result, PostingResult) and not result.replayed) == 1
    assert count(books, "journal") == 2


@pytest.mark.inv("INV-LED-25")
async def test_inv_led_25_a_voided_voucher_is_not_reversed(books: Books) -> None:
    original = await manual(books)
    async with books.write() as uow:
        mirror = await DRAFTS.void(uow, original, reason="اشتباه در حساب")
    for target in (original, mirror.journal_id):
        error = await refused(books, target, AZAR)
        assert (error.code, error.params) == (ErrorCode.LEDGER_JOURNAL_REVERSAL_NOT_ALLOWED, {"reason": "voided"})


@pytest.mark.inv("INV-LED-25", "INV-LED-19")
async def test_inv_led_25_the_period_of_the_reversal_must_be_open(books: Books) -> None:
    """دورهٔ سند اصلی می‌تواند بسته باشد؛ برای همین برگشت هست. دورهٔ خود برگشت باید باز باشد."""
    original = await manual(books, journal_date=NOWRUZ_1405)
    calendar = FiscalCalendarService()
    async with books.write() as uow:
        await calendar.set_period_status(uow, books.periods()[0]["id"], "closed", reason=None)
    assert (await refused(books, original, NOWRUZ_1405)).code is ErrorCode.LEDGER_PERIOD_CLOSED
    async with books.write() as uow:
        await DRAFTS.reverse(uow, original, on=AZAR)


@pytest.mark.inv("INV-LED-25")
async def test_inv_led_25_the_module_reverses_by_its_document(books: Books) -> None:
    """ماژول شناسهٔ سند حسابداری را لازم ندارد؛ لغو دوباره همان پاسخ است و از صفحهٔ دفتر کل شدنی نیست."""
    invoice = FakeInvoice(books.company_id, NOWRUZ_1405, Decimal(1000), Decimal(100), books.account("1302"))
    async with books.write() as uow:
        posted = await MODULE.confirm(uow, invoice)
    assert (await refused(books, posted.journal_id, AZAR)).code is ErrorCode.LEDGER_JOURNAL_REVERSE_VIA_SOURCE
    async with books.write() as uow:
        cancelled = await MODULE.cancel(uow, invoice, AZAR)
        assert (await MODULE.cancel(uow, invoice, AZAR)).replayed
    row = journal(books, cancelled.journal_id)
    assert (row["source_doc_id"], row["source_event"], row["source_doc_no"]) == (invoice.id, "cancel", "F-1")
    assert books.balance(books.account("6101")) == books.balance(books.account("3202")) == 0
    unknown = FakeInvoice(books.company_id, AZAR, Decimal(1), Decimal(0), books.account("1302"))
    async with books.write() as uow:
        error = await refusal(uow, MODULE.cancel(uow, unknown, AZAR))
    assert error is not None
    assert error.code is ErrorCode.LEDGER_JOURNAL_NOT_FOUND


@pytest.mark.inv("INV-LED-25", "INV-LED-26")
async def test_inv_led_25_each_voucher_of_one_document_is_cancelled(books: Books) -> None:
    """فاکتوری با دو سند (ثبت و دریافت): لغو هر کدام رویداد خودش را دارد و دومی به کلید اولی نمی‌خورد."""
    cash = books.account(SUSPENSE)
    invoice = FakeInvoice(books.company_id, AZAR, Decimal(1000), Decimal(100), books.account("1302"))
    async with books.write() as uow:
        await MODULE.confirm(uow, invoice)
        await MODULE.settle(uow, invoice, cash)
    async with books.write() as uow:
        second = await MODULE.cancel(uow, invoice, AZAR, SETTLE)
        first = await MODULE.cancel(uow, invoice, AZAR)
        assert (await MODULE.cancel(uow, invoice, AZAR, SETTLE)).replayed
    events = [journal(books, result.journal_id)["source_event"] for result in (first, second)]
    assert events == ["cancel", "cancel:settle"]
    for code in (SUSPENSE, "1302", "6101", "3202"):
        assert books.balance(books.account(code)) == 0


@pytest.mark.inv("INV-LED-25", "INV-LED-26")
async def test_inv_led_25_a_taken_event_is_refused_and_the_module_goes_on(books: Books) -> None:
    """رویداد لغوی که سند دیگری گرفته است ۴۰۹ خواناست، نه نقض یکتایی؛ تراکنش ماژول هنوز کار می‌کند."""
    invoice = FakeInvoice(books.company_id, AZAR, Decimal(1000), Decimal(100), books.account("1302"))
    async with books.write() as uow:
        posted = await MODULE.confirm(uow, invoice)
        await MODULE.settle(uow, invoice, books.account(SUSPENSE))
        call = LEDGER.reverse(uow, posted.journal_id, on=AZAR, caller_module="fake", source_event=SETTLE)
        with pytest.raises(ProblemError) as caught:
            await call
        await MODULE.cancel(uow, invoice, AZAR)
    assert caught.value.code is ErrorCode.LEDGER_POSTING_SOURCE_CONFLICT
    assert caught.value.params == {"reference": "2"}
    assert count(books, "journal") == 3


@pytest.mark.inv("INV-LED-25")
async def test_inv_led_25_a_reversal_is_voided_and_not_reversed(books: Books) -> None:
    """الف ← برگشت ب ← برگشت ج، سند الف را زنده می‌کرد ولی برگشت دوبارهٔ الف «انجام شد» می‌گفت و کاری نمی‌کرد."""
    account = books.account(SUSPENSE)
    original = await manual(books, 700)
    async with books.write() as uow:
        reversal = await DRAFTS.reverse(uow, original, on=AZAR)
    error = await refused(books, reversal.journal_id, AZAR)
    assert (error.code, error.params) == (ErrorCode.LEDGER_JOURNAL_REVERSAL_NOT_ALLOWED, {"reason": "is_reversal"})
    assert books.balance(account) == 0
    async with books.write() as uow:  # راه درست: ابطال برگشت، و سپس برگشت تازه
        await DRAFTS.void(uow, reversal.journal_id, reason="برگشت لازم نبود")
    assert books.balance(account) == 700
    async with books.write() as uow:
        again = await DRAFTS.reverse(uow, original, on=AZAR)
    assert not again.replayed
    assert books.balance(account) == 0


@pytest.mark.inv("INV-LED-25", "INV-LED-26")
async def test_inv_led_26_a_replay_says_the_voucher_was_reversed(books: Books) -> None:
    """ثبت، برگشت و ثبت دوبارهٔ همان درخواست: پاسخ بار اول است، ولی می‌گوید سند برگشته و در دفتر اثری ندارد."""
    invoice = FakeInvoice(books.company_id, AZAR, Decimal(1000), Decimal(100), books.account("1302"))
    async with books.write() as uow:
        first = await MODULE.confirm(uow, invoice)
        cancelled = await MODULE.cancel(uow, invoice, AZAR)
    assert (first.reversed_by_journal_id, cancelled.reversed_by_journal_id) == (None, None)
    async with books.write() as uow:
        again = await MODULE.confirm(uow, invoice)
        fixed = MODULE.posting(replace(invoice, net=Decimal(900)))
        [problem] = await LEDGER.validate(uow, fixed)
        with pytest.raises(ProblemError) as caught:
            await LEDGER.post(uow, fixed)
        corrected = await LEDGER.post(uow, fixed.model_copy(update={"source_event": "correct:1"}))
    assert (again.journal_id, again.replayed, again.reversed_by_journal_id) == (
        first.journal_id, True, cancelled.journal_id,
    )  # fmt: skip
    assert (caught.value.code, caught.value.params) == (
        ErrorCode.LEDGER_POSTING_SOURCE_CONFLICT, {"reference": "1"},
    )  # fmt: skip
    assert (problem.code, problem.params) == (caught.value.code.value, {"reference": "1"})
    assert corrected.replayed is False
    assert books.balance(books.account("1302")) == 1000


@pytest.mark.inv("INV-LED-25")
async def test_inv_led_25_who_may_reverse(books: Books) -> None:
    original = await manual(books)
    async with books.write(clerk(books, READ, "ledger.journal.void")) as uow:
        error = await refusal(uow, DRAFTS.reverse(uow, original, on=AZAR))
    assert error is not None
    assert error.code is ErrorCode.AUTH_FORBIDDEN
    async with books.write(clerk(books, READ, "ledger.journal.reverse")) as uow:
        await DRAFTS.reverse(uow, original, on=AZAR)


@pytest.mark.inv("INV-LED-25")
async def test_inv_led_25_a_reversal_works_with_an_account_that_was_switched_off(books: Books) -> None:
    """حسابی که پس از سند غیرفعال شده جلوی برگشت را نمی‌گیرد؛ وگرنه اشتباه قدیمی هرگز درست نمی‌شد."""
    unused = books.account("7304")  # حسابی که هیچ نگاشت لازمی به آن نیست
    original = await manual(books, lines=[side(books.account(SUSPENSE), 9), side(unused, 0, 9)])
    with books.session() as conn:
        conn.execute("UPDATE ledger.account SET is_active = false WHERE id = %s", (unused,))
    async with books.write() as uow:
        await DRAFTS.reverse(uow, original, on=AZAR)
    assert books.balance(unused) == 0
