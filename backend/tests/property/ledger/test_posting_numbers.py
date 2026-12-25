"""شمارهٔ عطف در هر سال شرکت یکتا و بی‌فاصله است، با برگشت تراکنش، بازپخش، ابطال و هزار سند هم‌زمان.

INV-LED-40، INV-NUM-01.
"""

from __future__ import annotations

import asyncio
import hashlib
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from tests.support.concurrency import failures, race
from tests.support.fake_module import line, request
from tests.support.ledger import Books, refusal
from tests.support.vouchers import AZAR, LEDGER, SUSPENSE, post

from hesabketab.ledger.api.posting import PostingRequest, PostingResult

pytestmark = pytest.mark.db


def simple(books: Books, amount: int = 5, source: UUID | None = None) -> PostingRequest:
    entries = [line(books.account(SUSPENSE), debit=amount), line(books.account("7205"), credit=amount)]
    return request(books.company_id, AZAR, entries, source_doc_id=source or uuid4())


def numbers(books: Books) -> list[int]:
    found = books.rows(
        "SELECT reference_no FROM ledger.journal WHERE company_id = %s ORDER BY reference_no", books.company_id
    )
    return [row["reference_no"] for row in found]


def assert_linked(books: Books) -> None:
    """هر سند همان شماره‌ای را دارد که `core` برای همان سند صادر کرده است."""
    apart = books.rows(
        "SELECT j.id FROM ledger.journal j LEFT JOIN core.number_issued n"
        "   ON n.tenant_id = j.tenant_id AND n.id = j.number_issued_id AND n.value = j.reference_no AND n.doc_id = j.id"
        " WHERE j.company_id = %s AND n.id IS NULL",
        books.company_id,
    )
    assert apart == []


STEPS = st.lists(st.sampled_from(("post", "rollback", "replay", "void", "reverse", "bad")), min_size=1, max_size=12)


@pytest.mark.inv("INV-LED-40", "INV-NUM-01")
@settings(max_examples=25, suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(steps=STEPS)
async def test_inv_num_01_reference_numbers_gapless(books: Books, steps: list[str]) -> None:
    """هر ترتیبی از ثبت، برگشت تراکنش، بازپخش، سند نادرست، ابطال و معکوس: شماره‌ها ۱ تا n و بی سوراخ."""
    posted: list[tuple[PostingRequest, PostingResult]] = []
    expected = len(numbers(books))
    for step in steps:
        if step == "rollback":
            async with books.discard() as uow:
                await LEDGER.post(uow, simple(books))
        elif step == "bad":
            async with books.write() as uow:
                assert await refusal(uow, LEDGER.post(uow, _uneven(books))) is not None
        elif step == "post" or not posted:
            req = simple(books)
            posted.append((req, await post(books, req)))
            expected += 1
        elif step == "replay":
            req, first = posted[-1]
            assert (await post(books, req)).reference_no == first.reference_no
        else:
            _, first = posted.pop()
            async with books.write() as uow:
                if step == "void":
                    await LEDGER.void(uow, first.journal_id, reason="آزمون شماره", caller_module="fake")
                else:
                    await LEDGER.reverse(uow, first.journal_id, on=AZAR, caller_module="fake")
            expected += 1
        assert numbers(books) == list(range(1, expected + 1))
    assert_linked(books)


def _uneven(books: Books) -> PostingRequest:
    entries = [line(books.account(SUSPENSE), debit=5), line(books.account("7205"), credit=4)]
    return request(books.company_id, AZAR, entries)


@pytest.mark.inv("INV-LED-40", "INV-NUM-01")
async def test_inv_led_40_numbers_stay_gapless_when_every_third_command_fails(books: Books) -> None:
    """سی فرمان هم‌زمان که یک‌سومشان پس از گرفتن شماره برمی‌گردد."""

    class Broken(Exception):  # noqa: N818 — خطای فرضی ماژول
        pass

    async def command(index: int) -> PostingResult:
        async with books.write() as uow:
            result = await LEDGER.post(uow, simple(books))
            if index % 3 == 0:
                raise Broken
            return result

    lost = failures(await race(30, command))
    assert len(lost) == 10
    assert all(isinstance(error, Broken) for error in lost)
    assert numbers(books) == list(range(1, 21))
    assert_linked(books)


@dataclass
class Crowd:
    """صف سندهایی که چند کارگر با هم خالی می‌کنند."""

    books: Books
    waiting: list[PostingRequest]
    errors: list[Exception] = field(default_factory=list)

    async def work(self) -> None:
        while self.waiting:
            req = self.waiting.pop()
            try:
                await post(self.books, req)
            except Exception as failed:  # noqa: BLE001 — همه گزارش می‌شوند
                self.errors.append(failed)


def _draw(*seed: object) -> int:
    """عدد دلخواه ولی تکرارشدنی."""
    return int.from_bytes(hashlib.sha256(repr(seed).encode()).digest()[:8])


def _shuffled[T](items: list[T], seed: int) -> list[T]:
    order = sorted(range(len(items)), key=lambda index: _draw(seed, index))
    return [items[index] for index in order]


@pytest.mark.serial
@pytest.mark.inv("INV-LED-40", "INV-LED-01")
async def test_inv_led_40_a_thousand_vouchers_without_a_deadlock(books: Books) -> None:
    """هزار سند روی همان ده حساب با ترتیب تصادفی سطرها، در روزها و ماه‌های مختلف، از هشت اتصال.

    نه بن‌بست، نه شمارهٔ گم‌شده، نه ماندهٔ اشتباه: ماندهٔ جدول کمکی هم با جمع سطرها یکی است.
    """
    codes = ["1302", "1304", "1305", "3202", "3203", "5301", "6202", "7205", "7301", "7304"]
    accounts = [books.account(code) for code in codes]
    waiting, expected = [], dict.fromkeys(accounts, Decimal(0))
    for number in range(1000):
        chosen = _shuffled(accounts, number)[:4]
        first, second = (1 + _draw(number, side) % 10**6 for side in ("first", "second"))
        made = [
            line(chosen[0], debit=first), line(chosen[1], debit=second),
            line(chosen[2], credit=first), line(chosen[3], credit=second),
        ]  # fmt: skip
        for account, amount in zip(chosen, (first, second, -first, -second), strict=True):
            expected[account] += amount
        on = AZAR + timedelta(days=_draw(number, "day") % 120 - 60)
        waiting.append(request(books.company_id, on, _shuffled(made, number)))
    crowd = Crowd(books, waiting)
    async with asyncio.timeout(300), asyncio.TaskGroup() as workers:
        for _ in range(8):
            workers.create_task(crowd.work())
    assert crowd.errors == []
    assert numbers(books) == list(range(1, 1001))
    assert {account: books.balance(account) for account in accounts} == expected
    assert_linked(books)
