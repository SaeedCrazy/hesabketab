"""ابطال سند موقت: سند آینه، شمارهٔ عطف بی‌فاصله، و مسابقه با برگشت (INV-LED-24، INV-LED-08)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from tests.support.concurrency import failures, race
from tests.support.fake_module import FakeInvoice, FakeInvoiceModule, keyed, line, request
from tests.support.ledger import NOWRUZ_1405, Books, refusal
from tests.support.vouchers import (
    AZAR,
    DRAFTS,
    LEDGER,
    READ,
    SUSPENSE,
    add_branch,
    clerk,
    count,
    draft,
    drafted,
    finalize,
    journal,
    lines,
    post,
    submit,
)

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.calendar import FiscalCalendarService
from hesabketab.ledger.api.posting import PostingResult

pytestmark = pytest.mark.db
VOID, REVERSE = "ledger.journal.void", "ledger.journal.reverse"
WHY = "اشتباه در حساب"
MODULE = FakeInvoiceModule()


async def manual(books: Books, amount: int = 100, **more: object) -> UUID:
    saved = await drafted(books, draft(books, amount=amount, **more))
    assert (await submit(books, saved)).outcome == "posted"
    return saved.id


async def void(books: Books, journal_id: UUID, reason: str = WHY, **who: object) -> PostingResult:
    async with books.write(**who) as uow:  # type: ignore[arg-type]
        return await DRAFTS.void(uow, journal_id, reason=reason)


async def refused_void(books: Books, journal_id: UUID, reason: str = WHY, **who: object) -> ProblemError:
    async with books.write(**who) as uow:  # type: ignore[arg-type]
        refused = await refusal(uow, DRAFTS.void(uow, journal_id, reason=reason))
    assert refused is not None
    return refused


@pytest.mark.inv("INV-LED-24")
async def test_inv_led_24_a_void_is_a_mirror_of_the_same_day(books: Books) -> None:
    """سند آینه تاریخ سند اصلی را دارد، نه امروز؛ هر دو باطل‌اند و ماندهٔ هیچ حسابی نمی‌ماند."""
    original = await manual(books, 700, journal_date=NOWRUZ_1405)
    mirror = await void(books, original)
    first, second = journal(books, original), journal(books, mirror.journal_id)
    assert (first["status"], first["void_reason"], first["reference_no"]) == ("voided", WHY, 1)
    assert (second["status"], second["journal_type"], second["journal_date"]) == ("voided", "void", NOWRUZ_1405)
    assert (second["void_of_journal_id"], second["reference_no"]) == (original, 2)
    swapped = [(row["account_id"], row["credit_base"], row["debit_base"]) for row in lines(books, mirror.journal_id)]
    assert swapped == [(row["account_id"], row["debit_base"], row["credit_base"]) for row in lines(books, original)]
    assert books.balance(books.account(SUSPENSE)) == 0
    [event] = books.events("ledger.journal.voided")
    assert event["aggregate_id"] == original
    [audit] = books.audits("ledger.journal.voided", original)
    assert (audit["reason"], audit["details"]["void_journal_id"]) == (WHY, str(mirror.journal_id))


@pytest.mark.inv("INV-LED-24")
async def test_inv_led_24_voiding_twice(books: Books) -> None:
    """همان ابطال دوباره پاسخ بار اول است؛ با دلیل دیگر، سند پیش‌تر باطل شده است. سند آینه هم باطل نمی‌شود."""
    original = await manual(books)
    first = await void(books, original)
    again = await void(books, original)
    assert (again.journal_id, again.replayed) == (first.journal_id, True)
    for target, reason in ((original, "دلیل دیگری"), (first.journal_id, WHY)):
        refused = await refused_void(books, target, reason)
        assert (refused.code, refused.params) == (
            ErrorCode.LEDGER_JOURNAL_VOID_NOT_ALLOWED,
            {"reason": "already_voided"},
        )
    assert count(books, "journal") == 2


@pytest.mark.parametrize("reason", ["", "   ", "چرا", "‌‌‌‌‌‌"])
@pytest.mark.inv("INV-LED-24")
async def test_inv_led_24_a_void_says_why(books: Books, reason: str) -> None:
    original = await manual(books)
    assert (await refused_void(books, original, reason)).code is ErrorCode.LEDGER_REQUEST_REASON_REQUIRED
    assert journal(books, original)["status"] == "temporary"


@pytest.mark.inv("INV-LED-24")
async def test_inv_led_24_a_permanent_voucher_is_not_voided(books: Books) -> None:
    original = await manual(books)
    finalize(books, AZAR)
    refused = await refused_void(books, original)
    assert (refused.code, refused.params) == (ErrorCode.LEDGER_JOURNAL_VOID_NOT_ALLOWED, {"reason": "permanent"})
    async with books.write() as uow:
        reversal = await DRAFTS.reverse(uow, original, on=date(2026, 11, 23))
    assert journal(books, reversal.journal_id)["status"] == "temporary"


@pytest.mark.inv("INV-LED-24", "INV-LED-25")
async def test_inv_led_24_a_reversed_voucher_is_not_voided(books: Books) -> None:
    """وگرنه اثر سند دو بار برمی‌گشت. راه درست باطل کردن خود سند برگشت است، و پس از آن اصلی دوباره آزاد است."""
    original = await manual(books, 300)
    async with books.write() as uow:
        reversal = await DRAFTS.reverse(uow, original, on=AZAR)
    refused = await refused_void(books, original)
    assert refused.params == {"reason": "has_reversal"}
    await void(books, reversal.journal_id)
    assert books.balance(books.account(SUSPENSE)) == 300
    await void(books, original)
    assert books.balance(books.account(SUSPENSE)) == 0


@pytest.mark.inv("INV-LED-24")
async def test_inv_led_24_a_module_voucher_is_voided_by_its_module(books: Books) -> None:
    """ابطال سند فاکتور از صفحهٔ دفتر کل، فاکتور «ثبت‌شده» بی سند می‌گذاشت."""
    invoice = FakeInvoice(books.company_id, AZAR, Decimal(100), Decimal(10), books.account("1302"))
    async with books.write() as uow:
        posted = await MODULE.confirm(uow, invoice)
    refused = await refused_void(books, posted.journal_id)
    assert (refused.code, refused.params) == (ErrorCode.LEDGER_JOURNAL_REVERSE_VIA_SOURCE, {"module": "fake"})
    async with books.write() as uow:
        stranger = await refusal(uow, LEDGER.void(uow, posted.journal_id, reason=WHY, caller_module="sales"))
        assert stranger is not None
        assert stranger.code is ErrorCode.LEDGER_JOURNAL_REVERSE_VIA_SOURCE
        await LEDGER.void(uow, posted.journal_id, reason=WHY, caller_module="fake")
    assert journal(books, posted.journal_id)["status"] == "voided"
    async with books.write() as uow:  # ابطال کلید مبدأ را آزاد می‌کند: فاکتور درست‌شده دوباره سند می‌گیرد
        fresh = await MODULE.confirm(uow, invoice)
    assert (fresh.replayed, fresh.reference_no) == (False, 3)


@pytest.mark.inv("INV-LED-24")
async def test_inv_led_24_a_year_end_voucher_is_not_voided_here(books: Books) -> None:
    """سند تسعیر و بستن سال را فقط همان فرایند خودش برمی‌گرداند."""
    entries = [line(books.account(SUSPENSE), debit=5), line(books.account("7205"), credit=5)]
    source = {"source_module": "ledger", "source_doc_type": "ledger.fx_run", "journal_type": "fx_revaluation"}
    posted = await post(books, request(books.company_id, AZAR, entries, **source))
    refused = await refused_void(books, posted.journal_id)
    assert (refused.code, refused.params) == (ErrorCode.LEDGER_JOURNAL_REVERSE_VIA_SOURCE, {"module": "ledger"})


@pytest.mark.inv("INV-LED-19", "INV-LED-24")
async def test_inv_led_24_a_void_belongs_to_its_period(books: Books) -> None:
    """دورهٔ بسته ابطال نمی‌پذیرد؛ دورهٔ نیمه‌بسته فقط از دارندهٔ مجوزش."""
    original = await manual(books)
    period = books.periods()[8]["id"]
    member = clerk(books, READ, VOID)
    async with books.write() as uow:
        await FiscalCalendarService().set_period_status(uow, period, "soft_closed", reason=None)
    assert (await refused_void(books, original, member=member)).code is ErrorCode.LEDGER_PERIOD_SOFT_CLOSED
    async with books.write() as uow:
        for earlier in books.periods()[:9]:
            await FiscalCalendarService().set_period_status(uow, earlier["id"], "closed", reason=None)
    assert (await refused_void(books, original)).code is ErrorCode.LEDGER_PERIOD_CLOSED
    async with books.write() as uow:
        await FiscalCalendarService().set_period_status(uow, period, "soft_closed", reason="ابطال سند اشتباه")
    mirror = await void(books, original)
    assert journal(books, mirror.journal_id)["soft_close_override"] is True


@pytest.mark.inv("INV-LED-24")
async def test_inv_led_24_who_may_void(books: Books) -> None:
    """خواندن مجوز ابطال نیست؛ سند شعبهٔ دیگر و سند کسب‌وکار دیگر اصلاً دیده نمی‌شود."""
    branch, other = add_branch(books, "b1"), add_branch(books, "b2")
    original = await manual(books, branch_id=branch)
    assert (await refused_void(books, original, member=clerk(books, READ))).code is ErrorCode.AUTH_FORBIDDEN
    outsider = clerk(books, READ, VOID, branch=[other])
    assert (await refused_void(books, original, member=outsider)).code is ErrorCode.LEDGER_JOURNAL_NOT_FOUND
    assert (await refused_void(books, uuid4())).code is ErrorCode.LEDGER_JOURNAL_NOT_FOUND
    refused = await refused_void(books, original, actor_via="assistant")
    assert refused.code is ErrorCode.ASSISTANT_PRINCIPAL_WRITE_FORBIDDEN
    async with books.write(clerk(books, READ, VOID, branch=[branch])) as uow:
        await DRAFTS.void(uow, original, reason=WHY)


@pytest.mark.inv("INV-LED-24", "INV-LED-25")
async def test_inv_led_24_void_against_reverse(books: Books) -> None:
    """ابطال و برگشت هم‌زمان یک سند: درست یکی انجام می‌شود، بن‌بست نیست، و شمارهٔ بازنده سوراخ نمی‌ماند."""
    for _ in range(5):
        original = await manual(books, 40)

        async def act(index: int, original: UUID = original) -> PostingResult:
            async with books.write() as uow:
                if index % 2:
                    return await DRAFTS.reverse(uow, original, on=AZAR)
                return await DRAFTS.void(uow, original, reason=WHY)

        results = await race(4, act)
        won = {result.journal_id for result in results if isinstance(result, PostingResult)}
        assert len(won) == 1
        lost = failures(results)
        assert len(lost) == 2
        assert {error.code for error in lost if isinstance(error, ProblemError)} <= {
            ErrorCode.LEDGER_JOURNAL_VOID_NOT_ALLOWED,
            ErrorCode.LEDGER_JOURNAL_REVERSAL_NOT_ALLOWED,
        }
        assert all(isinstance(error, ProblemError) for error in lost)
    assert books.balance(books.account(SUSPENSE)) == 0
    numbers = books.rows(
        "SELECT reference_no FROM ledger.journal WHERE company_id = %s ORDER BY reference_no", books.company_id
    )
    assert [row["reference_no"] for row in numbers] == list(range(1, 11))


async def test_the_mirror_keeps_dimensions_rates_and_keys(books: Books) -> None:
    """هر ستونی که گزارش می‌خواند در سند آینه هم هست، وگرنه گزارش مرکز هزینه یا ارز صفر نمی‌شد."""
    entries = [line(books.account("1302"), debit=90, quantity=Decimal("1.5")), keyed("sales.revenue", credit=90)]
    posted = await post(books, request(books.company_id, AZAR, entries, source_module="fake"))
    async with books.write() as uow:
        mirror = await LEDGER.void(uow, posted.journal_id, reason=WHY, caller_module="fake")
    kept = [name for name in lines(books, posted.journal_id)[0] if name not in {
        "journal_id", "id", "debit_txn", "credit_txn", "debit_base", "credit_base", "line_no", "created_at",
    }]  # fmt: skip
    pairs = zip(lines(books, posted.journal_id), lines(books, mirror.journal_id), strict=True)
    for before, after in pairs:
        assert {name: before[name] for name in kept} == {name: after[name] for name in kept}
