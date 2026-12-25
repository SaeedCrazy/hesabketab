"""هر سندی که ثبت می‌شود تراز، یک‌طرفه و با دقت ارز خودش است؛ و ابطال یا برگشت هیچ مانده‌ای نمی‌گذارد (INV-LED-01، 04، 05).

سند درست و نادرست هر دو ساخته می‌شود و COMMIT واقعی است، پس تریگرهای معوق پایگاه داده هم داورند: خطای محصول پذیرفته است،
خطای پیش‌بینی‌نشدهٔ پایگاه داده نه.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st
from tests.support.fake_module import line, request, value
from tests.support.ledger import Books, refusal
from tests.support.vouchers import AZAR, LEDGER, dimension, journal, lines

from hesabketab.ledger.api.posting import PostingLine, PostingRequest, PostingResult

pytestmark = pytest.mark.db
SLOW = settings(max_examples=60, suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
PLAIN = ("1305", "1304", "7205", "7304", "5301", "6202")

rates = st.decimals(min_value=Decimal("0.0001"), max_value=Decimal(2_000_000), places=4)
dollars = st.decimals(min_value=Decimal("0.01"), max_value=Decimal(100_000), places=2)
rials = st.integers(1, 10**13).map(Decimal)


@dataclass(frozen=True)
class Entry:
    account: str
    side: str
    amount: Decimal
    rate: Decimal | None = None  # با نرخ: سطر دلاری بانک


entries = st.one_of(
    st.builds(Entry, st.sampled_from(PLAIN), st.sampled_from(("debit", "credit")), rials),
    st.builds(Entry, st.just("1102"), st.sampled_from(("debit", "credit")), dollars, rates),
)
# چند سطر دلخواه؛ سپس شاید سطری که سند را تراز می‌کند، شاید با خطای چند ریالی
vouchers = st.tuples(st.lists(entries, min_size=1, max_size=8), st.sampled_from((0, 0, 0, 1, -1, 3, None)))


def _lines(books: Books, bank: UUID, written: list[Entry], slip: int | None) -> list[PostingLine]:
    made = []
    for entry in written:
        more: dict[str, Any] = {entry.side: entry.amount}
        if entry.rate is not None:
            more |= {"currency": "USD", "exchange_rate": entry.rate, "dimensions": (value("bank_account", bank),)}
        made.append(line(books.account(entry.account), **more))
    if slip is not None:
        signed = sum(
            (1 if entry.side == "debit" else -1)
            * (entry.amount if entry.rate is None else (entry.amount * entry.rate).to_integral_value("ROUND_HALF_UP"))
            for entry in written
        )
        rest = Decimal(signed) + slip
        if rest:
            made.append(line(books.account("1305"), **{"credit" if rest > 0 else "debit": abs(rest)}))
    return made


@pytest.mark.inv("INV-LED-01", "INV-LED-04", "INV-LED-05")
@SLOW
@given(written=vouchers)
async def test_inv_led_01_every_posted_journal_balances(books: Books, written: tuple[list[Entry], int | None]) -> None:
    found = books.rows("SELECT id FROM ledger.dimension_value WHERE tenant_id = %s AND code = 'X1'", books.tenant.id)
    bank = found[0]["id"] if found else dimension(books, "bank_account")
    made = _lines(books, bank, *written)
    if len(made) < 2:
        event("one line")
        return
    req = request(books.company_id, AZAR, made)
    async with books.read() as uow:
        problems = await LEDGER.validate(uow, req)
    result: list[PostingResult] = []

    async with books.write() as uow:
        refused = await refusal(uow, _post(uow, req, result))
    assert [item.code for item in problems] == [item.code for item in ((refused and refused.errors) or ())]
    if refused is not None:
        event("refused")
        assert problems  # هر رد شدنی پیش از پایگاه داده و با جای ایراد گفته شده است
        return
    event("posted")
    _judge(books, result[0].journal_id, req)


async def _post(uow: Any, req: PostingRequest, result: list[PostingResult]) -> None:
    result.append(await LEDGER.post(uow, req))


def _judge(books: Books, journal_id: UUID, req: PostingRequest) -> None:
    row, stored = journal(books, journal_id), lines(books, journal_id)
    debit, credit = (sum(entry[name] for entry in stored) for name in ("debit_base", "credit_base"))
    assert debit == credit == row["total_debit_base"] == row["total_credit_base"] > 0
    assert row["line_count"] == len(stored)
    rounding = [entry for entry in stored if entry["line_kind"] == "rounding"]
    foreign = [entry for entry in stored if entry["currency"] != "IRR"]
    assert len(stored) == len(req.lines) + len(rounding)
    assert len(rounding) <= 1
    if rounding:
        assert rounding[0]["account_id"] == books.account("7303")
        assert 0 < rounding[0]["debit_base"] + rounding[0]["credit_base"] <= len(foreign)
    for entry in stored:
        assert entry["debit_base"] == 0 or entry["credit_base"] == 0
        # یک سنت ممکن است کمتر از یک ریال باشد، ولی مبلغ معامله صفر نیست
        assert (entry["debit_txn"] == 0) != (entry["credit_txn"] == 0)
        places = 0 if entry["currency"] == "IRR" else 2
        assert entry["debit_base"] % 1 == entry["credit_base"] % 1 == 0
        for name in ("debit_txn", "credit_txn"):
            assert entry[name].normalize().as_tuple().exponent >= -places


@pytest.mark.inv("INV-LED-24", "INV-LED-25")
@settings(max_examples=30, suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(
    written=st.lists(entries, min_size=1, max_size=6),
    void=st.booleans(),
    later=st.integers(0, 60),
)
async def test_void_and_reversal_net_zero(books: Books, written: list[Entry], void: bool, later: int) -> None:
    """پس از ابطال یا برگشت، جمع هر حساب، تفصیلی و ارز از این دو سند صفر است؛ به ارز پایه و به ارز معامله."""
    found = books.rows("SELECT id FROM ledger.dimension_value WHERE tenant_id = %s AND code = 'X1'", books.tenant.id)
    bank = found[0]["id"] if found else dimension(books, "bank_account")
    made = _lines(books, bank, written, 0)
    if len(made) < 2:
        return
    req = request(books.company_id, AZAR, made)
    result: list[PostingResult] = []
    async with books.write() as uow:
        if await refusal(uow, _post(uow, req, result)) is not None:
            event("refused")
            return
    original = result[0].journal_id
    async with books.write() as uow:
        if void:
            mirror = await LEDGER.void(uow, original, reason="آزمون ابطال", caller_module="fake")
        else:
            on = AZAR + timedelta(days=later)
            mirror = await LEDGER.reverse(uow, original, on=on, caller_module="fake")
    event("void" if void else "reversal")
    left = books.rows(
        "SELECT account_id, dim1_id, dim2_id, dim3_id, dim4_id, dim5_id, dim6_id, currency,"
        " sum(debit_txn - credit_txn) AS txn, sum(debit_base - credit_base) AS base, count(*) AS n"
        " FROM ledger.journal_line WHERE journal_id = ANY(%s) GROUP BY 1, 2, 3, 4, 5, 6, 7, 8",
        [original, mirror.journal_id],
    )
    assert left
    assert all(row["txn"] == row["base"] == 0 and row["n"] % 2 == 0 for row in left)
