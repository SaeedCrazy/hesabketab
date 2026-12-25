"""سند پر از ارجاع‌های گوناگون: شمار پرسش‌ها و پارامترها با شمار مقدارها زیاد نمی‌شود (۰۳ §۵-۴)."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from pydantic import ValidationError
from tests.support.fake_module import entity, line, request, value
from tests.support.ledger import Books
from tests.support.vouchers import AZAR, LEDGER, SUSPENSE, post, statements

from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.ledger.domain.posting import MAX_LINES
from hesabketab.ledger.infra.drafts import CodeRepository
from hesabketab.ledger.infra.posting import PostingRepository

pytestmark = pytest.mark.db
TYPES = ("party", "cost_center", "project", "bank_account", "cash_box", "employee")
WIDE = 70_000  # بیش از ۶۵٬۵۳۵، سقف پارامتر در پروتکل PostgreSQL


async def test_a_voucher_can_name_more_values_than_the_protocol_has_parameters(books: Books) -> None:
    """دوازده هزار سطر با شش تفصیلی متفاوت: پاسخ، ایراد همان سطرهاست، نه «پایگاه داده در دسترس نیست»."""
    account = books.account(SUSPENSE)
    lines = [line(account, debit=1, dimensions=[value(kind, uuid4()) for kind in TYPES]) for _ in range(12_000)]
    async with books.read() as uow:
        problems = await LEDGER.validate(uow, request(books.company_id, AZAR, lines))
    assert problems[0].pointer.startswith("/lines/0/dimensions/")
    assert problems[0].code == ErrorCode.REFERENCE_NOT_FOUND.value


async def test_every_long_list_is_one_parameter(books: Books) -> None:
    """همهٔ جست‌وجوهایی که فهرستشان را سند یا فایل کاربر می‌سازد، با نتیجهٔ درست."""
    posting, codes = PostingRepository(), CodeRepository()
    type_id = books.dimension_type("cost_center")
    known = books.rows(
        "INSERT INTO ledger.dimension_value (tenant_id, dimension_type_id, code, name) VALUES (%s, %s, 'W1', 'پهن')"
        " RETURNING id",
        books.tenant.id, type_id,
    )[0]["id"]  # fmt: skip
    ids = [uuid4() for _ in range(WIDE)]
    async with books.read() as uow:
        assert set(await posting.dimension_values(uow, [*ids, known])) == {known}
        assert await posting.entity_values(uow, [(type_id, item) for item in ids]) == {}
        assert set(await posting.dimension_types(uow, [*map(str, ids), "cost_center"])) == {"cost_center"}
        assert set(await codes.accounts(uow, books.company_id, [*map(str, ids), SUSPENSE])) == {SUSPENSE}
        found = await codes.dimension_values(
            uow, books.company_id, [*(("cost_center", str(item)) for item in ids), ("cost_center", "W1")]
        )
    assert {key: row["id"] for key, row in found.items()} == {("cost_center", "W1"): known}


async def test_unknown_currencies_and_rate_types_cost_one_question(books: Books) -> None:
    """هر کسی که مجوز سنجش سند دارد می‌توانست با هزار کد ساختگی هزار پرسش بسازد."""
    account = books.account("1102")

    async def asked(count: int) -> int:
        lines = [
            line(
                account,
                debit=1,
                currency=f"X{chr(65 + n // 26)}{chr(65 + n % 26)}",
                rate_type=f"rate_{n}",
                dimensions=[entity("bank_account", uuid4())],
            )
            for n in range(count)
        ]
        lines += [line(account, credit=1, currency="USD", rate_type=f"rate_{n}") for n in range(count)]
        async with books.read() as uow:
            with statements() as seen:
                assert await LEDGER.validate(uow, request(books.company_id, AZAR, lines))
        return len(seen)

    few = await asked(1)
    assert await asked(200) <= few


@pytest.mark.serial
async def test_the_longest_voucher_lets_the_others_through(books: Books) -> None:
    """شمارهٔ عطف تا COMMIT قفل است: بلندترین سند پذیرفتنی باید پیش از تمام شدن صبر ثبت‌های دیگر همان سال بنشیند."""
    account, other = books.account(SUSPENSE), books.account("7205")
    entries = [line(account, debit=1) if n % 2 else line(other, credit=1) for n in range(MAX_LINES)]
    longest = request(books.company_id, AZAR, entries)
    running = asyncio.ensure_future(post(books, longest))
    numbers = []
    while not running.done():
        numbers.append((await post(books, request(books.company_id, AZAR, entries[:2]))).reference_no)
    numbers.append((await running).reference_no)
    numbers.append((await post(books, request(books.company_id, AZAR, entries[:2]))).reference_no)
    assert sorted(numbers) == list(range(1, len(numbers) + 1))
    with pytest.raises(ValidationError):
        request(books.company_id, AZAR, [*entries, entries[0]])
