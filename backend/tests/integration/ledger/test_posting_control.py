"""حساب کنترلی فقط از ماژول خودش ثبت می‌گیرد (INV-LED-12)."""

from __future__ import annotations

from uuid import UUID

import pytest
from tests.support.fake_module import line, request, value
from tests.support.ledger import Books, fields, refusal
from tests.support.vouchers import AZAR, DRAFTS, LEDGER, SUSPENSE, dimension, draft, drafted, side

from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.ledger.api.posting import DimensionRef

pytestmark = pytest.mark.db


async def verdict(books: Books, account: UUID, module: str, *dims: DimensionRef) -> ErrorCode | str | None:
    entries = [line(account, debit=100, dimensions=dims), line(books.account(SUSPENSE), credit=100)]
    req = request(books.company_id, AZAR, entries, source_module=module, source_doc_type=f"{module}.doc")
    async with books.discard() as uow:
        refused = await refusal(uow, LEDGER.post(uow, req))
        if refused is None:
            return None
        [problem] = fields(refused)
        assert problem.pointer == "/lines/0/account"
        return problem.code
    raise AssertionError


@pytest.mark.parametrize(
    ("code", "allowed", "refused"),
    [
        ("1201", ("sales", "treasury", "migration"), ("inventory", "pos", "fake")),  # دریافتنی تجاری
        ("1401", ("inventory", "migration"), ("sales", "purchase", "fake")),  # موجودی کالا
        ("2101", ("assets", "migration"), ("purchase", "fake")),  # دارایی ثابت
    ],
)
@pytest.mark.inv("INV-LED-12")
async def test_inv_led_12_only_the_named_modules(
    books: Books, code: str, allowed: tuple[str, ...], refused: tuple[str, ...]
) -> None:
    dims = _required(books, code)
    for module in allowed:
        assert await verdict(books, books.account(code), module, *dims) is None, module
    for module in refused:
        assert await verdict(books, books.account(code), module, *dims) == ErrorCode.LEDGER_ACCOUNT_CONTROL_ONLY


def _required(books: Books, code: str) -> list[DimensionRef]:
    """یک مقدار برای هر تفصیلی اجباری این حساب."""
    wanted = books.rows(
        "SELECT t.code FROM ledger.account_dimension_rule r"
        " JOIN ledger.dimension_type t ON t.tenant_id = r.tenant_id AND t.id = r.dimension_type_id"
        " WHERE r.account_id = %s AND r.requirement = 'required'",
        books.account(code),
    )
    return [value(kind["code"], dimension(books, kind["code"])) for kind in wanted]


@pytest.mark.inv("INV-LED-12")
async def test_inv_led_12_a_person_never_writes_on_a_control_account(books: Books) -> None:
    """سند دستی روی حساب مشتری، موجودی یا «فقط سیستمی» دفتر معین را از دفتر کل جدا می‌کرد؛ پیش از ثبت گفته می‌شود."""
    one = {"party": dimension(books, "party")}
    system_only = books.rows(
        "SELECT id FROM ledger.account WHERE company_id = %s AND posting_policy = 'system_only' AND kind = 'posting'",
        books.company_id,
    )[0]["id"]
    for account, dims in ((books.account("1201"), one), (books.account("3101"), one), (system_only, {})):
        cmd = draft(books, side(account, 5, dimensions=dims), side(books.account("7205"), 0, 5))
        saved = await drafted(books, cmd)
        async with books.write() as uow:
            refused = await refusal(uow, DRAFTS.submit(uow, saved.id, saved.row_version))
        assert [(item.pointer, item.code) for item in fields(refused)] == [
            ("/lines/0/account_id", ErrorCode.LEDGER_ACCOUNT_CONTROL_ONLY.value)
        ]


@pytest.mark.inv("INV-LED-12")
async def test_inv_led_12_an_account_becomes_controlled_between_draft_and_submit(books: Books) -> None:
    """قاعده همان لحظهٔ ثبت سنجیده می‌شود، نه لحظهٔ نوشتن پیش‌نویس."""
    account = books.account("7304")
    saved = await drafted(books, draft(books, side(account, 5), side(books.account("7205"), 0, 5)))
    with books.session() as conn:
        conn.execute(
            "UPDATE ledger.account SET posting_policy = 'subledger_only', allowed_source_modules = '{treasury}'"
            " WHERE id = %s",
            (account,),
        )
    async with books.write() as uow:
        refused = await refusal(uow, DRAFTS.submit(uow, saved.id, saved.row_version))
    assert [item.code for item in fields(refused)] == [ErrorCode.LEDGER_ACCOUNT_CONTROL_ONLY.value]
