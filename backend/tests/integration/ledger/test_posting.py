"""ثبت سند ماژول در دفتر کل: سند کامل، گزارش همهٔ ایرادها با جای‌شان، و مبدأ درست (INV-LED-02 تا 11 و 27)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError
from tests.support.fake_module import FakeInvoice, FakeInvoiceModule, keyed, line, request, value
from tests.support.ledger import Books, fields, refusal
from tests.support.vouchers import AZAR, LEDGER, SUSPENSE, count, dimension, journal, lines, post

from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.ledger.api import AccountService
from hesabketab.ledger.api.posting import AccountRef, OwnVoucher, PostingLine, PostingRequest, PostingResult
from hesabketab.ledger.api.rates import FxRateService

pytestmark = pytest.mark.db
MODULE = FakeInvoiceModule()


async def refused(books: Books, req: PostingRequest) -> list[tuple[str, str]]:
    """جای و کد هر ایراد؛ `validate` و `post` باید یک چیز بگویند."""
    async with books.write() as uow:
        error = await refusal(uow, LEDGER.post(uow, req))
    found = [(item.pointer, item.code) for item in fields(error)]
    async with books.read() as uow:
        assert [(item.pointer, item.code) for item in await LEDGER.validate(uow, req)] == found
    return found


def pair(books: Books, amount: int | Decimal = 100) -> list[PostingLine]:
    return [line(books.account(SUSPENSE), debit=amount), line(books.account("7205"), credit=amount)]


# ---------------------------------------------------------------- سند درست


@pytest.mark.inv("INV-LED-02")
async def test_a_module_voucher_is_complete(books: Books) -> None:
    """سند ماژول با کلید نگاشت: حساب، قاعدهٔ نگاشت، مبدأ، شمارهٔ عطف، رویداد و ممیزی همه در یک تراکنش."""
    invoice = FakeInvoice(books.company_id, AZAR, Decimal(1000), Decimal(100), books.account("1302"), no="F-77")
    async with books.write() as uow:
        assert await LEDGER.validate(uow, MODULE.posting(invoice)) == []
        result = await MODULE.confirm(uow, invoice)
    row = journal(books, result.journal_id)
    assert (row["status"], row["journal_type"], row["source_module"], row["source_doc_no"]) == (
        "temporary", "module", "fake", "F-77",
    )  # fmt: skip
    assert (row["line_count"], row["total_debit_base"], row["total_credit_base"]) == (3, 1100, 1100)
    assert (row["reference_no"], result.reference_no, result.reference_text) == (1, 1, "1")
    assert (row["posted_by"], row["period_id"]) == (books.tenant.owner.user_id, books.periods()[8]["id"])
    stored = lines(books, result.journal_id)
    assert [entry["line_no"] for entry in stored] == [1, 2, 3]
    assert [entry["account_id"] for entry in stored] == [books.account(code) for code in ("1302", "6101", "3202")]
    assert [(entry["posting_key"], entry["source_line_ref"]) for entry in stored] == [
        (None, "total"), ("sales.revenue", "net"), ("tax.vat_payable", "vat"),
    ]  # fmt: skip
    assert stored[0]["posting_rule_id"] is None
    assert stored[1]["posting_rule_id"] == result.lines[1].posting_rule_id is not None
    [event] = books.events("ledger.journal.posted")
    assert event["payload"] | {"total_debit_base": "1100", "line_count": 3, "source_event": "post"} == event["payload"]
    [audit] = books.audits("ledger.journal.posted", result.journal_id)
    assert (audit["details"]["reference"], audit["details"]["total"]) == ("1", "1100")


async def test_a_failed_voucher_leaves_nothing(books: Books) -> None:
    """فراخوان پس از ثبت خطا بدهد، سند، شماره، رویداد و ممیزی با هم برمی‌گردند و شمارهٔ بعدی همان است."""

    async with books.discard() as uow:
        assert (await LEDGER.post(uow, request(books.company_id, AZAR, pair(books)))).reference_no == 1
    assert count(books, "journal") == count(books, "journal_line") == 0
    assert books.events("ledger.journal.posted") == books.audits("ledger.journal.posted") == []
    assert (await post(books, request(books.company_id, AZAR, pair(books)))).reference_no == 1


async def test_a_historic_voucher_keeps_the_rate_of_its_day(books: Books) -> None:
    async with books.write() as uow:
        await FxRateService().set_rate(uow, "official", "USD", AZAR, Decimal("612345.67"))
    bank = dimension(books, "bank_account")
    dims = (value("bank_account", bank),)
    entries = [
        line(books.account("1102"), debit=Decimal("10.55"), currency="USD", dimensions=dims),
        line(books.account("7205"), credit=6_460_247),
    ]
    result = await post(books, request(books.company_id, AZAR, entries))
    async with books.write() as uow:
        await FxRateService().set_rate(uow, "official", "USD", AZAR, Decimal(700_000))
    [first, _] = lines(books, result.journal_id)
    assert (first["exchange_rate"], first["debit_txn"], first["debit_base"]) == (
        Decimal("612345.67"), Decimal("10.55"), 6_460_247,
    )  # fmt: skip
    assert first["rate_type_id"] is not None


# ---------------------------------------------------------------- ایرادها با جای‌شان


@pytest.mark.inv("INV-LED-01", "INV-LED-03")
async def test_inv_led_03_totals_and_memo_totals_balance_apart(books: Books) -> None:
    """حساب انتظامی و حساب عادی هر کدام جدا تراز می‌شود؛ جمع کل تراز کافی نیست."""
    uneven = [line(books.account(SUSPENSE), debit=100), line(books.account("7205"), credit=99)]
    assert await refused(books, request(books.company_id, AZAR, uneven)) == [
        ("/lines", ErrorCode.LEDGER_JOURNAL_UNBALANCED.value)
    ]
    memo = books.account("8103")
    party = (value("party", dimension(books, "party")),)
    mixed = [line(memo, debit=100, dimensions=party), line(books.account("7205"), credit=100)]
    assert await refused(books, request(books.company_id, AZAR, mixed)) == [
        ("/lines", ErrorCode.LEDGER_JOURNAL_MEMO_UNBALANCED.value)
    ]
    both = [
        *pair(books),
        line(memo, debit=500, dimensions=party),
        line(books.account("8203"), credit=500, dimensions=party),
    ]
    row = journal(books, (await post(books, request(books.company_id, AZAR, both))).journal_id)
    assert (row["total_debit_base"], row["memo_debit_base"], row["memo_credit_base"]) == (600, 500, 500)


@pytest.mark.inv("INV-LED-10", "INV-LED-11")
async def test_inv_led_10_only_active_leaf_accounts_of_the_company(books: Books) -> None:
    """حساب گروه، حساب غیرفعال و حسابی که مال این شرکت نیست؛ هر سه در یک پاسخ و هر کدام با سطر خودش."""
    off = books.account("7304")
    with books.session() as conn:
        conn.execute("UPDATE ledger.account SET is_active = false WHERE id = %s", (off,))
    entries = [
        line(books.account("13"), debit=1),
        line(off, debit=1),
        line(uuid4(), credit=1),
        line(books.account("7205"), credit=1),
    ]
    code = ErrorCode.LEDGER_ACCOUNT_NOT_POSTABLE.value
    assert await refused(books, request(books.company_id, AZAR, entries)) == [
        ("/lines/0/account", code),
        ("/lines/1/account", code),
        ("/lines/2/account/account_id", code),
    ]


@pytest.mark.inv("INV-LED-04", "INV-LED-05")
async def test_inv_led_05_amounts_say_what_is_wrong(books: Books) -> None:
    """صفر، کسر ریال، مبلغ بزرگ‌تر از گنجایش و مبلغ پایهٔ ناهمخوان، هر کدام با دلیل خودش."""
    bad = [
        line(books.account(SUSPENSE), debit=0),
        line(books.account(SUSPENSE), debit=Decimal("10.5")),
        line(books.account(SUSPENSE), debit=5, amount_base=Decimal(6)),
        line(books.account(SUSPENSE), debit=5, exchange_rate=Decimal(2)),
        line(books.account(SUSPENSE), debit=5, currency="USD", exchange_rate=Decimal(2)),
        line(books.account("7205"), credit=5),
    ]
    async with books.write() as uow:
        error = await refusal(uow, LEDGER.post(uow, request(books.company_id, AZAR, bad)))
        problems = await LEDGER.validate(uow, request(books.company_id, AZAR, bad))
    assert [item.pointer for item in fields(error)] == [item.pointer for item in problems]
    assert [(item.pointer, item.params.get("reason")) for item in problems] == [
        ("/lines/0/amount", "zero"),
        ("/lines/1/amount", "precision"),
        ("/lines/2/amount_base", "base_mismatch"),
        ("/lines/3/exchange_rate", "base_rate"),
        ("/lines/4/currency", None),  # حساب فقط ریالی
    ]
    assert problems[0].params["line"] == 1
    with pytest.raises(ValidationError):
        line(books.account(SUSPENSE), debit=Decimal("NaN"))
    with pytest.raises(ValidationError):
        line(books.account(SUSPENSE), debit=-1)


@pytest.mark.inv("INV-LED-07")
async def test_inv_led_07_a_base_only_line_belongs_to_revaluation(books: Books) -> None:
    """سطری که فقط مبلغ پایه دارد در سند ماژول رد می‌شود و در سند تسعیر دفتر کل پذیرفته است، حتی با مبلغ پایهٔ بی ارز."""
    bank = dimension(books, "bank_account")
    adjustment = line(
        books.account("1102"), debit=0, currency="USD", exchange_rate=Decimal(700_000), amount_base=Decimal(900),
        line_kind="base_adjustment", dimensions=(value("bank_account", bank),),
    )  # fmt: skip
    entries = [adjustment, line(books.account("7205"), credit=900)]
    assert await refused(books, request(books.company_id, AZAR, entries)) == [
        ("/lines/0/line_kind", ErrorCode.LEDGER_JOURNAL_LINE_AMOUNT_INVALID.value)
    ]
    source = {"source_module": "ledger", "source_doc_type": "ledger.fx_run", "journal_type": "fx_revaluation"}
    result = await post(books, request(books.company_id, AZAR, entries, **source))
    [first, _] = lines(books, result.journal_id)
    assert (first["line_kind"], first["debit_txn"], first["debit_base"]) == ("base_adjustment", 0, 900)

    empty = [adjustment.model_copy(update={"amount_base": Decimal(0)}), entries[1]]
    assert await refused(books, request(books.company_id, AZAR, empty, **source)) == [
        ("/lines/0/amount_base", ErrorCode.LEDGER_JOURNAL_LINE_AMOUNT_INVALID.value)
    ]


async def test_a_missing_mapping_names_the_line(books: Books) -> None:
    entries = [line(books.account(SUSPENSE), debit=7), keyed("sales.no_such_key", credit=7)]
    assert await refused(books, request(books.company_id, AZAR, entries)) == [
        ("/lines/1/account/posting_key", ErrorCode.LEDGER_MAPPING_MISSING.value)
    ]


async def test_a_one_currency_voucher_balances_in_that_currency(books: Books) -> None:
    """سند تماماً دلاری که فقط به ریال تراز است اشتباه نرخ را پنهان می‌کند؛ رد می‌شود."""
    bank = dimension(books, "bank_account")
    dims = (value("bank_account", bank),)
    entries = [
        line(books.account("1102"), debit=10, currency="USD", exchange_rate=Decimal(600_000), dimensions=dims),
        line(books.account("1102"), credit=12, currency="USD", exchange_rate=Decimal(500_000), dimensions=dims),
    ]
    async with books.read() as uow:
        [problem] = await LEDGER.validate(uow, request(books.company_id, AZAR, entries))
    assert (problem.code, problem.params) == (
        ErrorCode.LEDGER_JOURNAL_TXN_UNBALANCED.value, {"currency": "USD", "debit": "10", "credit": "12"},
    )  # fmt: skip


async def test_every_problem_is_reported_at_once(books: Books) -> None:
    """سند صدسطری با سه ایراد، سه ایراد می‌دهد، نه اولی را."""
    entries: Sequence[PostingLine] = [
        line(uuid4(), debit=1),
        *(line(books.account(SUSPENSE), debit=1) for _ in range(97)),
        keyed("sales.no_such_key", credit=98),
        line(books.account("7205"), credit=Decimal("0.5")),
    ]
    found = await refused(books, request(books.company_id, AZAR, entries))
    assert sorted(pointer for pointer, _ in found) == [
        "/lines/0/account/account_id", "/lines/98/account/posting_key", "/lines/99/amount",
    ]  # fmt: skip


async def test_a_voucher_with_thousands_of_mistakes_stops_early(books: Books) -> None:
    async with books.write() as uow:
        entries = [line(uuid4(), debit=1) for _ in range(3000)]
        error = await refusal(uow, LEDGER.post(uow, request(books.company_id, AZAR, entries)))
    assert 0 < len(fields(error)) <= 200


# ---------------------------------------------------------------- مبدأ و نوع


@pytest.mark.inv("INV-LED-27")
async def test_inv_led_27_the_origin_fits_the_type(books: Books) -> None:
    """ماژول سند دستی و سیستمی نمی‌زند و به نام دفتر کل سند نمی‌زند؛ سند ورودی واحد مبلغ می‌گوید."""
    for wrong in ({"source_module": "ledger", "source_doc_type": "ledger.x"}, {"journal_type": "fx_revaluation"}):
        assert await refused(books, request(books.company_id, AZAR, pair(books), **wrong)) == [
            ("/source_module", ErrorCode.VALIDATION_INVALID.value)
        ]
    for kind in ("manual", "opening", "closing_pl", "void", "reversal"):
        with pytest.raises(ValidationError):
            request(books.company_id, AZAR, pair(books), journal_type=kind)


@pytest.mark.inv("INV-LED-27", "INV-LED-41")
async def test_inv_led_41_imported_vouchers_state_their_unit(books: Books) -> None:
    history = {"journal_type": "history_import", "source_module": "migration", "source_doc_type": "migration.voucher"}
    assert await refused(books, request(books.company_id, AZAR, pair(books), **history)) == [
        ("/input_amount_unit", ErrorCode.LEDGER_IMPORT_AMOUNT_UNIT_REQUIRED.value)
    ]
    result = await post(books, request(books.company_id, AZAR, pair(books), input_amount_unit="IRT", **history))
    assert journal(books, result.journal_id)["input_amount_unit"] == "IRT"


@pytest.mark.inv("INV-LED-27", "INV-LED-09")
async def test_inv_led_27_a_manual_voucher_needs_its_gate(books: Books) -> None:
    """کد خود دفتر کل هم نمی‌تواند سند دستی را بی دروازهٔ تأیید ثبت کند: این خطای برنامه‌نویسی است، نه خطای کاربر."""
    req = request(books.company_id, AZAR, pair(books), source_module="ledger", source_doc_type="ledger.journal_draft")
    async with books.discard() as uow:
        with pytest.raises(RuntimeError):
            await LEDGER.post_own(uow, req, OwnVoucher(journal_id=uuid4(), journal_type="manual"))


async def test_a_branch_or_an_adjusted_voucher_of_nobody(books: Books) -> None:
    found = await refused(
        books, request(books.company_id, AZAR, pair(books), branch_id=uuid4(), adjusts_journal_id=uuid4())
    )
    missing = ErrorCode.REFERENCE_NOT_FOUND.value
    assert found == [("/adjusts_journal_id", missing), ("/branch_id", missing)]


async def test_identical_lines_can_be_merged(books: Books) -> None:
    entries = [line(books.account(SUSPENSE), debit=3) for _ in range(50)] + [line(books.account("7205"), credit=150)]
    merged = await post(books, request(books.company_id, AZAR, entries, aggregate_identical_lines=True))
    assert [(row["debit_base"], row["credit_base"]) for row in lines(books, merged.journal_id)] == [(150, 0), (0, 150)]


# ده سطر ۰٫۰۳ دلاری: هر کدام ۳۷٬۰۳۶ ریال، ولی ۰٫۳۰ دلار ۳۷۰٬۳۶۵ ریال است، نه ۳۷۰٬۳۶۰
SPLITS = [(10, "0.03", "1234549", 370_360), (6, "0.01", "1234555", 74_076)]


@pytest.mark.parametrize(("many", "cents", "rate", "total"), SPLITS)
@pytest.mark.inv("INV-LED-01", "INV-LED-06")
async def test_inv_led_06_merging_never_refuses_a_balanced_voucher(
    books: Books, many: int, cents: str, rate: str, total: int
) -> None:
    """سندی که بی ادغام تراز است با ادغام هم همان سند است: گروهی که جمعش عوض می‌شد ادغام نمی‌شود."""
    dims = (value("bank_account", dimension(books, "bank_account")),)
    money = {"currency": "USD", "exchange_rate": Decimal(rate), "dimensions": dims}
    entries = [
        *(line(books.account("1102"), debit=Decimal(cents), **money) for _ in range(many)),  # type: ignore[arg-type]
        *(line(books.account("7205"), credit=total // 2) for _ in range(2)),
    ]
    plain = await post(books, request(books.company_id, AZAR, entries))
    merged = await post(books, request(books.company_id, AZAR, entries, aggregate_identical_lines=True))
    assert journal(books, plain.journal_id)["total_debit_base"] == total
    assert journal(books, merged.journal_id)["total_debit_base"] == total
    assert len(lines(books, plain.journal_id)) == many + 2
    assert [row["credit_base"] for row in lines(books, merged.journal_id) if row["credit_base"]] == [total]


async def test_merging_stops_where_the_column_ends(books: Books) -> None:
    """سه مبلغ که هر کدام جا می‌شوند و جمعشان نه: سطرها جدا می‌مانند، نه خطای پایگاه داده."""
    dims = (value("bank_account", dimension(books, "bank_account")),)
    huge = {"currency": "USD", "exchange_rate": Decimal("0.0001"), "dimensions": dims}
    entries = [line(books.account("1102"), debit=6 * 10**19, **huge) for _ in range(3)]  # type: ignore[arg-type]
    entries.append(line(books.account("7205"), credit=18 * 10**15))
    merged = await post(books, request(books.company_id, AZAR, entries, aggregate_identical_lines=True))
    assert len(lines(books, merged.journal_id)) == 4


def test_the_contract_has_no_floats_and_no_extras() -> None:
    account = AccountRef(account_id=uuid4())
    for wrong in ({"amount": 1.5}, {"amount": "1", "note": "x"}, {"amount": "1e30"}, {"amount": "Infinity"}):
        with pytest.raises(ValidationError):
            PostingLine.model_validate({"account": account, "side": "debit", **wrong})
    with pytest.raises(ValidationError):
        AccountRef(account_id=uuid4(), posting_key="sales.revenue")
    with pytest.raises(ValidationError):
        PostingRequest.model_validate({"company_id": uuid4(), "journal_date": date(2026, 11, 22), "lines": []})
    assert PostingResult.model_fields["replayed"].default is False


async def test_an_attribute_no_rule_could_match_is_refused(books: Books) -> None:
    """کلید بی پیشوند با هیچ شرط نگاشتی جور نمی‌شود؛ پس به جای رفتن بی‌خبر به حساب پیش‌فرض همان‌جا رد می‌شود."""
    async with books.write() as uow:
        await AccountService().apply_extension(uow, books.company_id, "ir.cafe", 1)
    for group, code in (("MENU", "7104"), ("RETAIL", "7101")):
        entry = keyed("inventory.cogs", debit=5, attributes={"attr:item_posting_group": group})
        result = await post(books, request(books.company_id, AZAR, [entry, line(books.account(SUSPENSE), credit=5)]))
        assert result.lines[0].account_id == books.account(code)
    with pytest.raises(ValidationError):
        keyed("inventory.cogs", debit=5, attributes={"item_posting_group": "MENU"})
