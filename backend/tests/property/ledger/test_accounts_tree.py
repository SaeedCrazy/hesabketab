"""درخت حساب پس از هر دنباله‌ای از فرمان‌ها درست می‌ماند و ماندهٔ هیچ حسابی عوض نمی‌شود (INV-LED-16).

داور پرس‌وجوی جداگانه‌ای است که از هیچ تابع محصول کمک نمی‌گیرد. هر مثال در یک تراکنش اجرا و برگردانده می‌شود.
"""

from __future__ import annotations

from typing import Any, Final, Literal

import pytest
from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st
from pydantic import TypeAdapter
from sqlalchemy import text
from tests.support.ledger import NOWRUZ_1405, RENT, SALES, Books, refusal

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.api.accounts import AccountCreate, AccountService, AccountUpdate
from hesabketab.ledger.domain.accounts import Level, code_problem, recoded, slot_conflicts
from hesabketab.ledger.domain.fields import AccountCode, DimensionCode, YearCode

ACCOUNTS = AccountService()
Kind = Literal["create", "group", "posting", "move", "delete", "off", "on", "type"]
KINDS: Final[tuple[Kind, ...]] = ("create", "group", "posting", "move", "delete", "off", "on", "type")
TREE = text(
    "SELECT a.id, a.parent_id, a.level, a.code, a.kind, a.account_type, a.is_active, a.row_version,"
    " a.company_id = p.company_id AS same_company, p.level AS parent_level, p.code AS parent_code,"
    " p.kind AS parent_kind, p.account_type AS parent_type, p.is_active AS parent_active"
    " FROM ledger.account a LEFT JOIN ledger.account p ON p.id = a.parent_id WHERE a.company_id = :company"
)
POSTED = text("SELECT account_id, sum(debit_base - credit_base) AS balance FROM ledger.journal_line GROUP BY 1")


async def tree(uow: UnitOfWork, books: Books) -> list[dict[str, Any]]:
    found = (await uow.session.execute(TREE, {"company": books.company_id})).mappings()
    return sorted((dict(row) for row in found), key=lambda row: (row["level"], row["code"]))


def assert_sound(accounts: list[dict[str, Any]]) -> None:
    assert len({a["code"] for a in accounts}) == len(accounts)
    for account in accounts:
        code = account["code"]
        assert len(code) == {1: 1, 2: 2, 3: 4}[account["level"]], code  # سطح‌های قالب: ۱، ۱ و ۲ رقم
        if account["parent_id"] is None:
            assert account["level"] == 1
            continue
        assert account["same_company"]
        assert account["level"] == account["parent_level"] + 1  # پس دور ممکن نیست
        assert account["parent_kind"] == "group"
        assert account["account_type"] == account["parent_type"]
        assert code.startswith(account["parent_code"])
        assert account["parent_active"] or not account["is_active"]


async def apply(uow: UnitOfWork, books: Books, accounts: list[dict[str, Any]], step: tuple[Kind, int, int, int]) -> str:
    kind, first, second, tail = step
    account = accounts[first % len(accounts)]
    account_id, version = account["id"], account["row_version"]
    match kind:
        case "create":
            command = AccountCreate(
                company_id=books.company_id, parent_id=account_id, code=f"{account['code']}{tail:02d}", name="تازه"
            )
            refused = await refusal(uow, ACCOUNTS.create(uow, command))
        case "move":
            target = accounts[second % len(accounts)]["id"]
            refused = await refusal(uow, ACCOUNTS.move(uow, account_id, target, None))
        case "delete":
            refused = await refusal(uow, ACCOUNTS.delete(uow, account_id, version))
        case "group" | "posting":
            refused = await refusal(uow, ACCOUNTS.update(uow, account_id, AccountUpdate(kind=kind), version))
        case "type":
            refused = await refusal(
                uow, ACCOUNTS.update(uow, account_id, AccountUpdate(account_type="equity"), version)
            )
        case _:
            refused = await refusal(
                uow, ACCOUNTS.update(uow, account_id, AccountUpdate(is_active=kind == "on"), version)
            )
    return f"{kind}: {'done' if refused is None else refused.code}"


@pytest.fixture
def posted(books: Books) -> Books:
    books.post(NOWRUZ_1405, [(books.account(RENT), 750, 0), (books.account(SALES), 0, 750)])
    return books


@pytest.mark.db
@pytest.mark.inv("INV-LED-16")
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(
    steps=st.lists(
        st.tuples(st.sampled_from(KINDS), st.integers(0, 300), st.integers(0, 300), st.integers(0, 99)),
        min_size=1,
        max_size=8,
    )
)
async def test_inv_led_16_the_tree_stays_sound(posted: Books, steps: list[tuple[Kind, int, int, int]]) -> None:
    async with posted.discard() as uow:
        balances = dict((await uow.session.execute(POSTED)).tuples().all())
        kinds = {a["id"]: (a["kind"], a["account_type"]) for a in await tree(uow, posted)}
        for step in steps:
            outcome = await apply(uow, posted, await tree(uow, posted), step)
            event(outcome)
            # قیدهای پایان تراکنش همین حالا: اگر سرویس چیزی را رد نکرده که COMMIT رد می‌کند، آزمون می‌افتد
            await uow.session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            await uow.session.execute(text("SET CONSTRAINTS ALL DEFERRED"))
            after = await tree(uow, posted)
            assert_sound(after)
            assert dict((await uow.session.execute(POSTED)).tuples().all()) == balances, outcome
            # حساب سنددار نه نوعش عوض می‌شود، نه گروه می‌شود و نه حذف
            now = {a["id"]: (a["kind"], a["account_type"]) for a in after}
            assert all(now.get(account_id) == kinds[account_id] for account_id in balances), outcome


digits = st.text("0123456789", min_size=1, max_size=4)


@pytest.mark.inv("INV-LED-16")
@given(old=digits, new=digits, tail=digits, lengths=st.lists(st.integers(1, 4), min_size=1, max_size=5))
def test_recoding_keeps_a_code_valid(old: str, new: str, tail: str, lengths: list[int]) -> None:
    """کد پس از جابه‌جایی همان دنباله را دارد؛ کد هم‌طول با سطح‌ها همیشه پذیرفته و کد یک‌رقم بلندتر همیشه رد می‌شود."""
    assert recoded(old + tail, old, new) == new + tail
    levels = [Level(number, length) for number, length in enumerate(lengths, start=1)]
    code = "7" * sum(lengths)
    parent = "7" * sum(lengths[:-1]) or None
    assert not code_problem(code, len(lengths), parent, "hierarchical", levels)
    assert code_problem(code + "7", len(lengths), parent, "hierarchical", levels)
    assert code_problem(code, len(lengths) + 1, parent, "hierarchical", levels)
    assert not code_problem("هر-کدی", len(lengths), None, "free", levels)


requirements = st.sampled_from(["required", "optional", "forbidden"])


@pytest.mark.inv("INV-LED-14")
@given(rules=st.dictionaries(st.sampled_from("abcdefgh"), st.tuples(st.integers(1, 3), requirements)))
def test_inv_led_14_a_required_type_is_alone_in_its_slot(rules: dict[str, tuple[int, Any]]) -> None:
    conflicts = slot_conflicts((code, slot, requirement) for code, (slot, requirement) in rules.items())
    for code, (slot, requirement) in rules.items():
        others = [r for c, (s, r) in rules.items() if s == slot and c != code and r != "forbidden"]
        clash = requirement != "forbidden" and bool(others) and "required" in [requirement, *others]
        assert (code in conflicts) == clash


CODES: Final = {
    "account": TypeAdapter[str](AccountCode),
    "dimension": TypeAdapter[str](DimensionCode),
    "year": TypeAdapter[str](YearCode),
}


@pytest.mark.parametrize("kind", CODES)
@given(data=st.data())
def test_a_code_of_the_published_shape_is_accepted_and_kept_in_latin_digits(kind: str, data: st.DataObject) -> None:
    """شکلی که سند API نشان می‌دهد همان است که سرویس می‌پذیرد؛ «۱۲۰۱» و «1201» یک کد می‌شوند."""
    adapter = CODES[kind]
    written = data.draw(st.from_regex(adapter.json_schema()["pattern"], fullmatch=True))
    kept = adapter.validate_python(written)
    assert kept.isascii()
    assert len(kept) == len(written)
    assert [int(c) for c in kept if c.isdigit()] == [int(c) for c in written if c.isdigit()]
