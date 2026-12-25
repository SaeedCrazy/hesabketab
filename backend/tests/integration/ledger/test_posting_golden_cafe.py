"""یک سال کامل یک کافه: هشتصد سند از خرید تا چک برگشتی و اصلاح، و ماندهٔ همهٔ حساب‌ها.

ماندهٔ موردانتظار سه بار و جدا از هم حساب می‌شود: از جمع رویدادهای کسب‌وکار (`facts` با عبارت `from`)، از جمع سادهٔ سطرهای
همان فایل، و در دفتر واقعی. هیچ‌کدام از دو راه نخست کد محصول را صدا نمی‌زند.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import pytest
from tests.support.clock import FrozenClock
from tests.support.database import Database
from tests.support.golden_cafe import GoldenCafe, golden_cafe
from tests.support.ledger import Books, open_books
from tests.support.tenants import SeedTenant

from hesabketab.kernel.db.engine import DbRouter

CAFE = golden_cafe()
EXPECTED = CAFE["expected"]
MENU = "7104"  # بهای تمام‌شدهٔ منو: قاعدهٔ بستهٔ صنفی کافه


def by_formula(formula: str, facts: Mapping[str, str]) -> Decimal:
    """«الف + ب - ج» روی جمع رویدادها."""
    total, sign = Decimal(0), 1
    for word in formula.split():
        if word in "+-":
            sign = 1 if word == "+" else -1
        else:
            total += sign * Decimal(facts[word])
            sign = 1
    return total


def rial(amount: str, rate: str) -> Decimal:
    return (Decimal(amount) * Decimal(rate)).quantize(Decimal(1), ROUND_HALF_UP)


def added_up(accounts: Mapping[str, str]) -> dict[str, dict[str, Decimal]]:
    """جمع سادهٔ سطرهای فایل برای هر حساب و هر تفصیلی. `accounts`: کلید نگاشت ← کد حساب قالب."""
    entries: dict[str, list[tuple[str, str, Decimal]]] = {}
    for voucher in CAFE["vouchers"]:
        if "action" in voucher:  # ابطال و برگشت: همان سطرها با طرف وارونه
            entries[voucher["ref"]] = [(code, value, -amount) for code, value, amount in entries[voucher["of"]]]
            continue
        found = entries[voucher["ref"]] = []
        for line in voucher["lines"]:
            code = line.get("account") or accounts[line["key"]]
            code = MENU if line.get("attributes") else code
            amount = rial(line.get("debit", "0"), line.get("rate", "1")) - rial(
                line.get("credit", "0"), line.get("rate", "1")
            )
            own = [v for kind, v in line.get("dimensions", {}).items() if kind not in {"cost_center", "project"}]
            found.append((code, own[0] if own else "", amount))
        for side, amount in voucher.get("rounding", {}).items():
            found.append((accounts["ledger.rounding"], "", Decimal(amount) * (1 if side == "debit" else -1)))
        assert sum(amount for _, _, amount in found) == 0, voucher["ref"]
    totals: dict[str, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for lines in entries.values():
        for code, value, amount in lines:
            totals[code][value] += amount
    return totals


def test_every_expected_balance_follows_from_the_facts() -> None:
    """و هیچ رویدادی نیست که در ماندهٔ هیچ حسابی ننشسته باشد."""
    named = {word for item in EXPECTED["balances"].values() for word in item["from"].split() if word not in "+-"}
    assert named == set(CAFE["facts"])
    for code, item in EXPECTED["balances"].items():
        assert by_formula(item["from"], CAFE["facts"]) == Decimal(item["balance"]), code
    amounts = {code: Decimal(item["balance"]) for code, item in EXPECTED["balances"].items()}
    assert sum(amounts.values()) == 0
    result = -sum(amount for code, amount in amounts.items() if code[0] in "67")
    assert (
        result == Decimal(EXPECTED["profit"]) == sum(amount for code, amount in amounts.items() if code[0] in "12345")
    )


@pytest.mark.db
@pytest.mark.inv("INV-LED-01", "INV-LED-03", "INV-LED-11", "INV-NUM-01")
async def test_inv_led_01_a_year_of_a_cafe(
    modules: None,
    db: Database,
    db_router: DbRouter,
    tenant_a: SeedTenant,
    frozen_clock: FrozenClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    books = await open_books(db, tenant_a, frozen_clock, monkeypatch, packs=tuple(CAFE["industry_packs"]))
    cafe = GoldenCafe(books, CAFE)
    await cafe.post()
    _same_as_the_file(books)
    _subledgers(books)
    _numbers(books, cafe)


def _same_as_the_file(books: Books) -> None:
    keys = books.rows(
        "SELECT posting_key, account_code FROM ledger.coa_template_posting_rule"
        " WHERE template_code = 'ir.general' AND conditions = '{}'"
    )
    plain = {
        code: sum(values.values())
        for code, values in added_up({k["posting_key"]: k["account_code"] for k in keys}).items()
    }
    expected = {code: Decimal(item["balance"]) for code, item in EXPECTED["balances"].items()}
    assert plain == expected
    stored = books.rows(
        "SELECT a.code, sum(l.debit_base - l.credit_base) AS balance, count(*) AS lines FROM ledger.journal_line l"
        " JOIN ledger.account a ON a.id = l.account_id WHERE l.company_id = %s GROUP BY a.code",
        books.company_id,
    )
    assert {row["code"]: row["balance"] for row in stored} == expected
    assert sum(row["lines"] for row in stored) == EXPECTED["lines"]


def _subledgers(books: Books) -> None:
    """ماندهٔ هر تفصیلی، و ماندهٔ ارزی حساب‌های ارزی."""
    found: dict[str, dict[str, Decimal]] = defaultdict(dict)
    foreign: dict[str, dict[str, Any]] = defaultdict(dict)
    for row in books.rows(
        "SELECT a.code, v.code AS value, l.currency, sum(l.debit_base - l.credit_base) AS base,"
        "  sum(l.debit_txn - l.credit_txn) AS txn"
        " FROM ledger.journal_line l JOIN ledger.account a ON a.id = l.account_id"
        " JOIN ledger.dimension_value v ON v.id = l.dim1_id WHERE l.company_id = %s GROUP BY 1, 2, 3",
        books.company_id,
    ):
        found[row["code"]][row["value"]] = found[row["code"]].get(row["value"], Decimal(0)) + row["base"]
        if row["currency"] != "IRR":
            foreign[row["code"]][row["value"]] = (row["currency"], row["txn"])
    assert found == {
        code: {value: Decimal(amount) for value, amount in values.items()}
        for code, values in EXPECTED["subledgers"].items()
    }
    assert foreign == {
        code: {value: (item["currency"], Decimal(item["balance"])) for value, item in values.items()}
        for code, values in EXPECTED["foreign"].items()
    }


def _numbers(books: Books, cafe: GoldenCafe) -> None:
    """شمارهٔ مرجع بی فاصله و به ترتیب ثبت؛ سند ابطال‌شده هم شماره‌اش را نگه می‌دارد."""
    rows = books.rows(
        "SELECT id, reference_no, status FROM ledger.journal WHERE company_id = %s ORDER BY reference_no",
        books.company_id,
    )
    assert [row["id"] for row in rows] == list(cafe.ids.values())
    assert [row["reference_no"] for row in rows] == list(range(1, EXPECTED["vouchers"] + 1))
    assert {row["id"] for row in rows if row["status"] == "voided"} == {
        cafe.ids["M-UTIL-TWICE"], cafe.ids["M-UTIL-VOID"],
    }  # fmt: skip
