"""مبلغ پایه یک بار گرد کردن حاصل‌ضرب دقیق است، با روش شرکت؛ سطر گرد کردن سقف دارد و اختلافی بی‌صدا نمی‌ماند.

INV-LED-06.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal, localcontext
from typing import Any
from uuid import uuid4

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from tests.support.fake_module import line, request, value
from tests.support.ledger import Books, refusal
from tests.support.vouchers import AZAR, LEDGER, dimension, journal, lines

from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.money import RoundingMode
from hesabketab.ledger.domain.posting import (
    VoucherLine,
    aggregate,
    balance_of,
    base_of,
    has_precision,
    rounding_difference,
)

MODES: dict[RoundingMode, str] = {
    "half_up": ROUND_HALF_UP, "half_even": ROUND_HALF_EVEN, "truncate": ROUND_DOWN,
}  # fmt: skip
ACCOUNTS = [uuid4() for _ in range(3)]
amounts = st.decimals(min_value=Decimal("0.0001"), max_value=Decimal("99999999999999.9999"), places=4)
rates = st.decimals(min_value=Decimal("0.00000001"), max_value=Decimal(99_999_999), places=8)
modes = st.sampled_from(sorted(MODES))


@pytest.mark.inv("INV-LED-06")
@given(txn=amounts, rate=rates, minor=st.integers(0, 4), mode=modes)
def test_inv_led_06_base_is_the_exact_product_rounded_once(
    txn: Decimal, rate: Decimal, minor: int, mode: RoundingMode
) -> None:
    """داور با دقت ۸۰ رقم؛ و همان کرانی که پایگاه داده می‌سنجد: کمتر از یک واحد پایه."""
    with localcontext(prec=80):
        judge = (txn * rate).quantize(Decimal(1).scaleb(-minor), rounding=MODES[mode])
        assert base_of(txn, rate, minor, mode) == judge
        assert abs(judge - txn * rate) < Decimal(1).scaleb(-minor)
    assert has_precision(judge, minor)


foreign_lines = st.lists(
    st.builds(
        lambda account, side, cents, rate, currency: VoucherLine(
            source=0, account_id=account, side=side, currency=currency, rate=rate,
            txn=Decimal(cents).scaleb(-2), base=base_of(Decimal(cents).scaleb(-2), rate, 0, "half_up"),
        ),
        st.sampled_from(ACCOUNTS), st.sampled_from(("debit", "credit")), st.integers(1, 10**8),
        st.sampled_from([Decimal("1.5"), Decimal("612345.67"), Decimal("0.3333")]),
        st.sampled_from(("USD", "EUR", "AED")),
    ),
    min_size=1, max_size=20,
)  # fmt: skip


@pytest.mark.inv("INV-LED-06")
@given(written=foreign_lines, slip=st.integers(-30, 30))
def test_inv_led_06_the_rounding_line_has_a_ceiling(written: list[VoucherLine], slip: int) -> None:
    """حداکثر یک ریال برای هر سطر ارزی. با سطر گرد کردن سند تراز است؛ بیش از آن سند رد می‌شود و گرد نمی‌شود."""
    total = balance_of(written)
    rest = total.debit - total.credit + slip
    closing = VoucherLine(
        source=1, account_id=ACCOUNTS[0], side="credit" if rest > 0 else "debit",
        currency="IRR", rate=Decimal(1), txn=abs(rest), base=abs(rest),
    )  # fmt: skip
    voucher = [*written, closing]
    whole = balance_of(voucher)
    found = rounding_difference(voucher, whole, "IRR", 0)
    difference = whole.debit - whole.credit
    assert difference == -slip
    if found is None:
        assert difference == 0 or abs(difference) > len(written)
        return
    side, amount = found
    assert 0 < amount <= len(written)
    assert difference + (amount if side == "debit" else -amount) == 0


@pytest.mark.inv("INV-LED-06")
@given(written=foreign_lines, mode=modes)
def test_inv_led_06_merging_keeps_the_amounts(written: list[VoucherLine], mode: RoundingMode) -> None:
    """ادغام نه مبلغ معامله را عوض می‌کند نه مبلغ پایه را، پس سندی که بی آن تراز بود با آن هم تراز است؛ و پایهٔ هر سطر
    هنوز با `txn × rate` می‌خواند. گروهی که ادغام نشده، درست همان است که جمعش عوض می‌شد."""
    written = [replace(entry, base=base_of(entry.txn, entry.rate, 0, mode)) for entry in written]
    merged = aggregate(written, 0, mode)
    assert balance_of(merged) == balance_of(written)
    for entry in written:
        before, after = ([other for other in group if _same(other, entry)] for group in (written, merged))
        assert sum(other.txn for other in after) == sum(other.txn for other in before)
        whole = (sum(other.txn for other in before) * entry.rate).quantize(Decimal(1), rounding=MODES[mode])
        assert len(after) == (1 if whole == sum(other.base for other in before) else len(before))
    for entry in merged:
        assert entry.base == (entry.txn * entry.rate).quantize(Decimal(1), rounding=MODES[mode])


@pytest.mark.inv("INV-LED-06")
def test_inv_led_06_a_merged_line_takes_the_first_place() -> None:
    """ترتیب بقیهٔ سطرها می‌ماند، هم برای گروه ادغام‌شده هم برای گروهی که جدا مانده است."""

    def usd(txn: str, rate: str, account: int) -> VoucherLine:
        amount, price = Decimal(txn), Decimal(rate)
        return VoucherLine(
            source=0, account_id=ACCOUNTS[account], side="debit", currency="USD", rate=price,
            txn=amount, base=base_of(amount, price, 0, "half_up"),
        )  # fmt: skip

    written = [usd("0.03", "1234549", 0), usd("1", "10", 1), usd("0.03", "1234549", 0), usd("2", "10", 1)]
    written += [usd("0.03", "1234549", 0)] * 8
    merged = aggregate(written, 0, "half_up")
    assert [entry.account_id for entry in merged] == [ACCOUNTS[0], ACCOUNTS[1], *[ACCOUNTS[0]] * 9]
    assert merged[1].txn == 3


def _same(left: VoucherLine, right: VoucherLine) -> bool:
    return (left.account_id, left.side, left.currency, left.rate) == (
        right.account_id, right.side, right.currency, right.rate,
    )  # fmt: skip


@pytest.mark.db
@pytest.mark.parametrize("mode", sorted(MODES))
@pytest.mark.inv("INV-LED-06")
@settings(max_examples=15, suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(cents=st.lists(st.integers(1, 10**6), min_size=2, max_size=6), rate=rates.filter(lambda r: r > 1))
async def test_inv_led_06_the_company_rounds_its_way(
    books: Books, mode: RoundingMode, cents: list[int], rate: Decimal
) -> None:
    """روش گرد کردن شرکت در خود سند دیده می‌شود، و اختلاف گرد کردن سطر آشکار حساب `ledger.rounding` است."""
    with books.db.admin() as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(books.tenant.id),))
        conn.execute(
            "UPDATE ledger.company_config SET fx_rounding_mode = %s WHERE company_id = %s", (mode, books.company_id)
        )
    found = books.rows("SELECT id FROM ledger.dimension_value WHERE tenant_id = %s AND code = 'X1'", books.tenant.id)
    dims = (value("bank_account", found[0]["id"] if found else dimension(books, "bank_account")),)
    bank = books.account("1102")
    money: dict[str, Any] = {"currency": "USD", "exchange_rate": rate, "dimensions": dims}
    made = [line(bank, debit=Decimal(cent).scaleb(-2), **money) for cent in cents]
    made.append(line(bank, credit=Decimal(sum(cents)).scaleb(-2), **money))
    async with books.write() as uow:
        req = request(books.company_id, AZAR, made)
        refused = await refusal(uow, LEDGER.post(uow, req))
    if refused is not None:  # فقط وقتی همهٔ سند کمتر از یک ریال است
        assert refused.errors is not None
        assert {item.code for item in refused.errors} == {ErrorCode.LEDGER_JOURNAL_LINE_AMOUNT_INVALID.value}
        return
    [row] = books.rows("SELECT id FROM ledger.journal WHERE source_doc_id = %s", req.source_doc_id)
    stored = lines(books, row["id"])
    for entry in stored[: len(made)]:
        txn = entry["debit_txn"] + entry["credit_txn"]
        assert entry["debit_base"] + entry["credit_base"] == (txn * rate).quantize(Decimal(1), rounding=MODES[mode])
    assert journal(books, row["id"])["total_debit_base"] == journal(books, row["id"])["total_credit_base"]
    assert all(entry["account_id"] == books.account("7303") for entry in stored[len(made) :])
