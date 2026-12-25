"""تاریخ سند و وضعیت دوره: بسته، نیمه‌بسته، قطعی، قفل ماژول، و مسابقه با بستن (INV-LED-19، INV-LED-21)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest
from tests.support.clock import FrozenClock
from tests.support.concurrency import race
from tests.support.fake_module import line, request
from tests.support.ledger import END_1405, NOWRUZ_1405, Books, behind, fields, refusal
from tests.support.tenants import Member
from tests.support.vouchers import (
    AZAR,
    DRAFTS,
    LEDGER,
    SUSPENSE,
    WRITERS,
    add_branch,
    clerk,
    draft,
    drafted,
    finalize,
    journal,
    post,
    submit,
)

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.calendar import FiscalCalendarService
from hesabketab.ledger.api.posting import PostingRequest, PostingResult

pytestmark = pytest.mark.db
CALENDAR = FiscalCalendarService()
OVERRIDE = "ledger.period.post_soft_closed"


def voucher(books: Books, on: date = AZAR, **more: object) -> PostingRequest:
    entries = [line(books.account(SUSPENSE), debit=5), line(books.account("7205"), credit=5)]
    return request(books.company_id, on, entries, **more)


async def verdict(books: Books, req: PostingRequest, by: Member | None = None) -> str | None:
    """کد ایراد تاریخ سند، یا None اگر ثبت شد (و برگردانده شد)."""
    async with books.write(by) as uow:
        refused = await refusal(uow, LEDGER.post(uow, req))
    if refused is None:
        return None
    if refused.code is ErrorCode.AUTH_FORBIDDEN:
        return refused.code.value
    [problem] = fields(refused)
    assert problem.pointer == "/journal_date"
    return problem.code


async def close(books: Books, count: int, status: str = "closed") -> None:
    """بستن `count` دورهٔ اول سال به ترتیب."""
    for period in books.periods()[:count]:
        async with books.write() as uow:
            await CALENDAR.set_period_status(uow, period["id"], status, reason=None)  # type: ignore[arg-type]


@pytest.mark.inv("INV-LED-19")
async def test_inv_led_19_a_closed_period_takes_no_voucher(books: Books) -> None:
    """مرز دوره روز آخر ماه است: ۳۱ فروردین در دورهٔ بسته و ۱ اردیبهشت در دورهٔ باز."""
    await close(books, 1)
    last = books.periods()[0]["end_date"]
    assert last == date(2026, 4, 20)
    assert await verdict(books, voucher(books, last)) == ErrorCode.LEDGER_PERIOD_CLOSED
    assert await verdict(books, voucher(books, last + timedelta(days=1))) is None
    late = await drafted(books, draft(books, journal_date=last))
    async with books.write() as uow:
        refused = await refusal(uow, DRAFTS.submit(uow, late.id, late.row_version))
    assert [(item.pointer, item.code) for item in fields(refused)] == [
        ("/journal_date", ErrorCode.LEDGER_PERIOD_CLOSED.value)
    ]


@pytest.mark.inv("INV-LED-19")
async def test_inv_led_19_a_soft_closed_period_needs_the_permission_and_the_wish(books: Books) -> None:
    """ماژول باید صریح بخواهد و کاربر باید مجوزش را داشته باشد."""
    period = books.periods()[8]["id"]
    async with books.write() as uow:
        await CALENDAR.set_period_status(uow, period, "soft_closed", reason=None)
    branch = add_branch(books, "b1")
    with_it, without, local = (
        clerk(books, *WRITERS, OVERRIDE), clerk(books, *WRITERS), clerk(books, *WRITERS, OVERRIDE, branch=[branch]),
    )  # fmt: skip
    assert await verdict(books, voucher(books), with_it) == ErrorCode.LEDGER_PERIOD_SOFT_CLOSED
    wish = voucher(books, soft_close_override=True)
    assert await verdict(books, wish, without) == ErrorCode.AUTH_FORBIDDEN
    result = await post(books, wish, with_it)
    assert journal(books, result.journal_id)["soft_close_override"] is True
    [audit] = books.audits("ledger.journal.posted", result.journal_id)
    assert audit["details"]["soft_close_override"] is True

    # سند دستی: خواستن لازم نیست و مجوز کافی است؛ نقش محدود به یک شعبه هم آن را در شعبهٔ خودش به کار می‌برد
    whole = await drafted(books)
    async with books.write(without) as uow:
        refused = await refusal(uow, DRAFTS.submit(uow, whole.id, whole.row_version))
    assert [item.code for item in fields(refused)] == [ErrorCode.LEDGER_PERIOD_SOFT_CLOSED.value]
    assert (await submit(books, whole, with_it)).outcome == "posted"
    own = await drafted(books, draft(books, branch_id=branch), local)
    assert (await submit(books, own, local)).outcome == "posted"


@pytest.mark.inv("INV-LED-19")
async def test_inv_led_19_void_and_reverse_ask_for_the_same_permission(books: Books) -> None:
    """ابطال و برگشت هم سند تازه‌ای در دورهٔ نیمه‌بسته می‌نشانند و همان مجوز را می‌خواهند."""
    does = (*WRITERS, "ledger.journal.void", "ledger.journal.reverse")
    without, with_it = clerk(books, *does), clerk(books, *does, OVERRIDE)
    first, second = await drafted(books), await drafted(books)
    for saved in (first, second):
        assert (await submit(books, saved)).outcome == "posted"
    async with books.write() as uow:
        await CALENDAR.set_period_status(uow, books.periods()[8]["id"], "soft_closed", reason=None)
    attempts: list[Callable[[UnitOfWork], Awaitable[PostingResult]]] = [
        lambda uow: DRAFTS.void(uow, first.id, reason="اشتباه در حساب"),
        lambda uow: DRAFTS.reverse(uow, second.id, on=AZAR),
    ]
    for call in attempts:
        async with books.write(without) as uow:
            refused = await refusal(uow, call(uow))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_PERIOD_SOFT_CLOSED
        async with books.write(with_it) as uow:
            done = await call(uow)
        assert journal(books, done.journal_id)["soft_close_override"] is True


@pytest.mark.inv("INV-LED-19")
async def test_inv_led_19_an_open_period_does_not_remember_a_useless_wish(books: Books) -> None:
    """پرچم فقط وقتی در سند می‌ماند که واقعاً از دورهٔ نیمه‌بسته گذشته باشد؛ وگرنه گزارش حسابرس پر از هشدار بیهوده می‌شد."""
    result = await post(books, voucher(books, soft_close_override=True))
    assert journal(books, result.journal_id)["soft_close_override"] is False


@pytest.mark.inv("INV-LED-19")
async def test_inv_led_19_a_module_lock_stops_that_module_only(books: Books) -> None:
    period = books.periods()[8]["id"]
    async with books.write() as uow:
        await CALENDAR.lock_module(uow, period, "sales", "بستن ماه فروش")
    assert await verdict(books, voucher(books, source_module="sales")) == ErrorCode.LEDGER_PERIOD_MODULE_LOCKED
    assert await verdict(books, voucher(books)) is None
    assert (await submit(books, await drafted(books))).outcome == "posted"


@pytest.mark.inv("INV-LED-19")
async def test_inv_led_19_outside_every_year(books: Books) -> None:
    for on in (NOWRUZ_1405 - timedelta(days=1), END_1405 + timedelta(days=1)):
        assert await verdict(books, voucher(books, on)) == ErrorCode.LEDGER_FISCAL_YEAR_NOT_FOUND_FOR_DATE
    for on in (NOWRUZ_1405, END_1405):
        assert await verdict(books, voucher(books, on)) is None


@pytest.mark.inv("INV-LED-21")
async def test_inv_led_21_no_voucher_before_the_finalized_day(books: Books) -> None:
    """روز بُرش هم بسته است؛ فردایش باز. سند موقت قبلی قطعی شده و سند تازه‌ای پشتش نمی‌نشیند."""
    result = await post(books, voucher(books))
    finalize(books, AZAR)
    assert journal(books, result.journal_id)["status"] == "permanent"
    for on in (NOWRUZ_1405, AZAR):
        assert await verdict(books, voucher(books, on)) == ErrorCode.LEDGER_PERIOD_FINALIZED
    assert await verdict(books, voucher(books, AZAR + timedelta(days=1))) is None


# ---------------------------------------------------------------- مسابقه


@pytest.mark.inv("INV-LED-19")
async def test_inv_led_19_closing_waits_for_a_running_posting(books: Books) -> None:
    """بستن دوره پشت سندی که هنوز commit نشده می‌ماند؛ پس گزارش پس از بستن سندی کم ندارد."""
    first = books.periods()[0]
    conn = books.open_session()
    try:
        entries = [(books.account(SUSPENSE), 5, 0), (books.account("7205"), 0, 5)]
        books.post(NOWRUZ_1405, entries, conn=conn)

        async def close_it() -> str | None:
            async with books.write() as uow:
                closing = CALENDAR.set_period_status(uow, first["id"], "closed", reason=None)
                refused = await refusal(uow, closing)
            return refused.code.value if refused else None

        await behind(books, close_it(), conn.commit)
    finally:
        conn.close()
    assert len(books.rows("SELECT id FROM ledger.journal WHERE company_id = %s", books.company_id)) == 1


@pytest.mark.inv("INV-LED-19")
async def test_inv_led_19_posting_waits_for_a_running_close(books: Books) -> None:
    """سند پشت بستنِ در جریان می‌ماند و پس از آن وضعیت تازه را می‌بیند، نه آنچه پیش از انتظار خوانده بود."""
    first = books.periods()[0]
    conn = books.open_session()
    try:
        conn.execute("UPDATE ledger.fiscal_period SET status = 'closed' WHERE id = %s", (first["id"],))
        found = await behind(books, verdict(books, voucher(books, NOWRUZ_1405)), conn.commit)
    finally:
        conn.close()
    assert found == ErrorCode.LEDGER_PERIOD_CLOSED


@pytest.mark.inv("INV-LED-19")
async def test_inv_led_19_posting_waits_for_a_closing_account(books: Books) -> None:
    """خاموش کردن حساب و ثبت روی آن هم‌زمان: یا سند پیش از خاموشی نشسته یا رد شده است."""
    account = books.account("7304")
    conn = books.open_session()
    entries = [line(account, debit=5), line(books.account("7205"), credit=5)]

    async def attempt() -> UUID | ProblemError:
        async with books.write() as uow:
            try:
                async with uow.savepoint():
                    return (await LEDGER.post(uow, request(books.company_id, AZAR, entries))).journal_id
            except ProblemError as refused:
                return refused

    try:
        conn.execute("SELECT 1 FROM ledger.account WHERE id = %s FOR UPDATE", (account,))  # همان قفل سرویس حساب
        conn.execute("UPDATE ledger.account SET is_active = false WHERE id = %s", (account,))
        found = await behind(books, attempt(), conn.commit)
    finally:
        conn.close()
    assert isinstance(found, ProblemError)
    assert [(item.pointer, item.code) for item in fields(found)] == [
        ("/lines/0/account", ErrorCode.LEDGER_ACCOUNT_NOT_POSTABLE.value)
    ]


@pytest.mark.inv("INV-LED-19")
async def test_inv_led_19_many_postings_against_one_close(books: Books) -> None:
    """ده ثبت و یک بستن با هم: هر سند یا ثبت شده یا «دوره بسته است» گرفته، و پس از بستن چیزی اضافه نشده است."""
    first = books.periods()[0]

    async def act(index: int) -> PostingResult | None:
        if index:
            return await post(books, voucher(books, NOWRUZ_1405))
        async with books.write() as uow:
            await CALENDAR.set_period_status(uow, first["id"], "closed", reason=None)
        return None

    results = await race(11, act)
    assert results[0] is None
    posted = [result for result in results if isinstance(result, PostingResult)]
    refused = [result for result in results if isinstance(result, ProblemError)]
    assert len(posted) + len(refused) == 10
    assert {item.code for error in refused for item in fields(error)} <= {ErrorCode.LEDGER_PERIOD_CLOSED.value}
    numbers = books.rows(
        "SELECT reference_no FROM ledger.journal WHERE company_id = %s ORDER BY reference_no", books.company_id
    )
    assert [row["reference_no"] for row in numbers] == list(range(1, len(posted) + 1))


# ---------------------------------------------------------------- مرز روز و سال کبیسه


@pytest.mark.inv("INV-LED-19")
async def test_inv_led_19_today_changes_at_midnight_in_tehran(books: Books, frozen_clock: FrozenClock) -> None:
    """رونوشت سند تاریخ «امروز» می‌گیرد و امروز به وقت تهران است: ۲۰:۲۹ و ۲۰:۳۱ گرینویچ دو روزند."""
    saved = await drafted(books)
    found: list[date] = []
    move: list[Callable[[], None]] = [
        lambda: _set(frozen_clock, 20, 29),
        lambda: _set(frozen_clock, 20, 31),
    ]
    for step in move:
        step()
        async with books.write() as uow:
            found.append((await DRAFTS.copy_to_draft(uow, saved.id)).journal_date)
    assert found == [AZAR, AZAR + timedelta(days=1)]


def _set(clock: FrozenClock, hour: int, minute: int) -> None:
    clock.set(datetime(2026, 11, 22, hour, minute, tzinfo=UTC))
