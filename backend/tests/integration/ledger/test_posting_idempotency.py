"""یک رویداد مبدأ یک سند: بازپخش، تعارض، و درخواست‌های هم‌زمان (INV-LED-26)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest
from tests.support.concurrency import failures, race
from tests.support.fake_module import FakeInvoice, FakeInvoiceModule, line, request
from tests.support.ledger import Books, add_company, open_books, refusal
from tests.support.vouchers import AZAR, LEDGER, SUSPENSE, count, finalize, post

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.posting import PostingRequest, PostingResult

pytestmark = pytest.mark.db
MODULE = FakeInvoiceModule()


def invoice(books: Books) -> FakeInvoice:
    return FakeInvoice(books.company_id, AZAR, Decimal(1000), Decimal(100), books.account("1302"))


@pytest.mark.inv("INV-LED-26")
async def test_inv_led_26_the_same_event_answers_the_first_result(books: Books) -> None:
    """بازپخش همان سند، همان شماره و همان سطرها را می‌دهد و نه رویدادی می‌سازد نه ممیزی و نه شماره‌ای می‌سوزاند."""
    doc = invoice(books)
    async with books.write() as uow:
        first = await MODULE.confirm(uow, doc)
        inside = await MODULE.confirm(uow, doc)  # در همان تراکنش
    async with books.write() as uow:
        later = await MODULE.confirm(uow, doc)
    assert first.replayed is False
    assert inside == later == first.model_copy(update={"replayed": True})
    assert count(books, "journal") == len(books.events("ledger.journal.posted")) == 1
    assert len(books.audits("ledger.journal.posted")) == 1
    assert (await post(books, MODULE.posting(invoice(books)))).reference_no == 2


@pytest.mark.inv("INV-LED-26")
async def test_inv_led_26_a_replay_answers_with_the_state_of_today(books: Books) -> None:
    """ماژولی که دوباره می‌پرسد باید بداند سندش هنوز موقت است یا قطعی شده؛ بقیهٔ پاسخ همان است."""
    doc = invoice(books)
    async with books.write() as uow:
        first = await MODULE.confirm(uow, doc)
    finalize(books, AZAR)
    async with books.write() as uow:
        later = await MODULE.confirm(uow, doc)
        voided = await LEDGER.post(uow, MODULE.posting(replace(invoice(books), on=AZAR.replace(day=23))))
        mirror = await LEDGER.void(uow, voided.journal_id, reason="اشتباه در مبلغ", caller_module="fake")
    assert (first.status, voided.status, mirror.status) == ("temporary", "temporary", "voided")
    assert later == first.model_copy(update={"replayed": True, "status": "permanent"})


CHANGES: dict[str, dict[str, object]] = {
    "amount": {"net": Decimal(1001)},
    "no": {"no": "F-2"},
    "day": {"on": AZAR.replace(day=23)},
}


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.inv("INV-LED-26")
async def test_inv_led_26_the_same_event_with_other_content_is_a_conflict(books: Books, change: str) -> None:
    """درهم از همهٔ درخواست است، نه فقط مبلغ: شمارهٔ فاکتور یا تاریخ دیگر هم محتوای دیگری است."""
    doc = invoice(books)
    async with books.write() as uow:
        await MODULE.confirm(uow, doc)
    other = MODULE.posting(replace(doc, **CHANGES[change]))  # type: ignore[arg-type]
    async with books.write() as uow:
        refused = await refusal(uow, LEDGER.post(uow, other))
        [problem] = await LEDGER.validate(uow, other)
    assert refused is not None
    assert (refused.code, refused.params) == (ErrorCode.LEDGER_POSTING_SOURCE_CONFLICT, {"reference": "1"})
    assert (problem.pointer, problem.code) == ("/source_doc_id", refused.code.value)
    assert count(books, "journal") == 1


@pytest.mark.inv("INV-LED-26")
async def test_inv_led_26_another_event_company_or_module_is_another_voucher(
    books: Books, monkeypatch: pytest.MonkeyPatch, frozen_clock: object
) -> None:
    doc = MODULE.posting(invoice(books))
    second = add_company(books.db, books.tenant)
    await open_books(books.db, books.tenant, frozen_clock, monkeypatch, company_id=second)  # type: ignore[arg-type]
    twin = Books(books.db, books.tenant, second)
    others: list[PostingRequest] = [
        doc.model_copy(update={"source_event": "correct:1"}),
        doc.model_copy(update={"source_module": "sales"}),
        doc.model_copy(update={"source_doc_type": "fake.credit_note"}),
        MODULE.posting(replace(invoice(twin), id=doc.source_doc_id)),
    ]
    numbers = [(await post(books, req)).reference_no for req in (doc, *others)]
    assert numbers == [1, 2, 3, 4, 1]  # شمارهٔ هر شرکت از یک


@pytest.mark.inv("INV-LED-26")
async def test_inv_led_26_writing_a_default_is_the_same_request(books: Books) -> None:
    """ننوشتن فیلد اختیاری و نوشتن مقدار پیش‌فرضش یک درخواست است، پس فیلد تازهٔ نسخهٔ بعد بازپخش را خراب نمی‌کند."""
    entries = [line(books.account(SUSPENSE), debit=5), line(books.account("7205"), credit=5)]
    first = request(books.company_id, AZAR, entries)
    explicit = request(
        books.company_id, AZAR, entries,
        source_doc_id=first.source_doc_id, rounding="to_rounding_account", aggregate_identical_lines=False,
        description="",
    )  # fmt: skip
    assert (await post(books, first)).replayed is False
    assert (await post(books, explicit)).replayed is True


@pytest.mark.inv("INV-LED-26")
async def test_inv_led_26_the_same_event_at_once(books: Books) -> None:
    """هشت کارگر با یک فاکتور: یک سند، یک شماره، و هفت بازپخش بی خطای پایگاه داده."""
    doc = invoice(books)
    results = await race(8, lambda _: post(books, MODULE.posting(doc)))
    assert failures(results) == []
    done = [result for result in results if isinstance(result, PostingResult)]
    assert len({result.journal_id for result in done}) == 1
    assert sorted(result.replayed for result in done) == [False] + [True] * 7
    assert (await post(books, MODULE.posting(invoice(books)))).reference_no == 2


@pytest.mark.inv("INV-LED-26")
async def test_inv_led_26_two_contents_at_once(books: Books) -> None:
    """همان مبدأ با دو مبلغ هم‌زمان: یکی می‌نشیند و دیگری ۴۰۹ می‌گیرد، نه ۵۰۰."""
    doc = invoice(books)
    variants = [MODULE.posting(replace(doc, net=Decimal(1000 + index % 2))) for index in range(6)]
    results = await race(6, lambda index: post(books, variants[index]))
    lost = failures(results)
    assert len(lost) == 3
    assert {error.code for error in lost if isinstance(error, ProblemError)} == {
        ErrorCode.LEDGER_POSTING_SOURCE_CONFLICT
    }
    assert count(books, "journal") == 1


@pytest.mark.inv("INV-LED-26")
async def test_inv_led_26_a_rolled_back_event_can_be_posted_again(books: Books) -> None:
    """اگر فرمان ماژول برگشت، کلید مبدأ هم آزاد می‌شود."""
    doc = invoice(books)
    async with books.discard() as uow:
        await MODULE.confirm(uow, doc)
    async with books.write() as uow:
        assert (await MODULE.confirm(uow, doc)).replayed is False
