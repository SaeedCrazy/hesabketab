"""حساب کنترلی، حساب ارزی و حساب ویژه: آنچه مانده‌شان را از زیردفتر یا نرخ روز جدا کند رد می‌شود (INV-LED-34..36)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
import pytest
from tests.support.concurrency import failures, race
from tests.support.ledger import NOWRUZ_1405, Books, behind, fields, refusal

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.accounts import AccountCreate, AccountOut, AccountService, AccountUpdate
from hesabketab.ledger.api.dimensions import DimensionService, DimensionValueCreate
from hesabketab.ledger.api.mapping import MappingService, PostingRuleIn, PostingRulePatch

pytestmark = pytest.mark.db
ACCOUNTS = AccountService()
DIMENSIONS = DimensionService()
MAPPING = MappingService()
REVENUE = "sales.revenue"
CLEARING = "ledger.opening_balance_clearing"
CONTROL = {"posting_policy": "subledger_only", "allowed_source_modules": ["treasury"]}


async def made(books: Books, code: str, **values: Any) -> AccountOut:
    async with books.write() as uow:
        command = AccountCreate(
            company_id=books.company_id, parent_id=books.account(code[:2]), code=code, name="حساب تازه", **values
        )
        return await ACCOUNTS.create(uow, command)


async def change(books: Books, account_id: UUID, **values: Any) -> ProblemError | None:
    async with books.write() as uow:
        now = books.account_row(account_id)["row_version"]
        return await refusal(uow, ACCOUNTS.update(uow, account_id, AccountUpdate(**values), now))


async def set_rules(books: Books, account_id: UUID, **rules: Any) -> ProblemError | None:
    async with books.write() as uow:
        return await refusal(uow, ACCOUNTS.set_dimension_rules(uow, account_id, rules))


def rules_of(books: Books, account_id: UUID) -> dict[str, str]:
    found = books.rows(
        "SELECT t.code, r.requirement FROM ledger.account_dimension_rule r"
        " JOIN ledger.dimension_type t ON t.id = r.dimension_type_id WHERE r.account_id = %s",
        account_id,
    )
    return {row["code"]: row["requirement"] for row in found}


# ---------------------------------------------------------------- حساب کنترلی


@pytest.mark.inv("INV-LED-34")
async def test_inv_led_34_a_control_account_always_names_its_party(books: Books) -> None:
    """بی تفصیلی اجباری، مانده با زیردفتر سطر به سطر مقایسه نمی‌شد و کنترل پایان دوره همیشه اختلاف داشت."""
    account = await made(books, "1240", subledger_kind="party", **CONTROL)
    assert rules_of(books, account.id) == {"party": "required"}
    for rules in ({}, {"party": "optional"}, {"cost_center": "required"}):
        refused = await set_rules(books, account.id, **rules)
        assert refused is not None, rules
        assert (refused.code, refused.params) == (
            ErrorCode.LEDGER_ACCOUNT_CONTROL_DIMENSION_REQUIRED, {"dimensions": ["party"]},
        )  # fmt: skip
    assert await set_rules(books, account.id, party="required", cost_center="optional") is None
    async with books.read() as uow:
        shown = await ACCOUNTS.dimension_rules(uow, account.id)
    assert (shown.rules, shown.locked) == ({"party": "required", "cost_center": "optional"}, ["party"])
    [audit] = books.audits("ledger.account.created", account.id)
    assert audit["details"]["dimension_rules"] == {"party": "required"}


@pytest.mark.inv("INV-LED-34")
async def test_inv_led_34_an_account_becomes_a_control_account(books: Books) -> None:
    account = await made(books, "1241")
    assert await set_rules(books, account.id, cost_center="optional") is None
    assert await change(books, account.id, subledger_kind="party", **CONTROL) is None
    assert rules_of(books, account.id) == {"cost_center": "optional", "party": "required"}
    # نوع دیگری که همان جایگاه را اجباری گرفته، جا برای تفصیلی زیردفتر نمی‌گذارد
    other = await made(books, "1242")
    assert await set_rules(books, other.id, bank_account="required") is None
    refused = await change(books, other.id, subledger_kind="party", **CONTROL)
    assert [e.pointer for e in fields(refused)] == ["/subledger_kind"]
    assert rules_of(books, other.id) == {"bank_account": "required"}


@pytest.mark.inv("INV-LED-34")
async def test_inv_led_34_a_cheque_account_names_a_party_or_a_bank(books: Books) -> None:
    """چک در جریان وصول به حساب بانکی بسته است و بقیهٔ چک‌ها به شخص؛ زیردفتر هر دو یک جایگاه دارد."""
    collection = books.account("1203")
    assert rules_of(books, collection)["bank_account"] == "required"
    assert await set_rules(books, collection, party="required") is None
    assert await set_rules(books, collection, bank_account="required") is None
    refused = await set_rules(books, collection, cost_center="required")
    assert refused is not None
    assert refused.code is ErrorCode.LEDGER_ACCOUNT_CONTROL_DIMENSION_REQUIRED
    assert {"party", "bank_account"} <= set(refused.params["dimensions"])
    assert rules_of(books, (await made(books, "1243", subledger_kind="cheque_receivable", **CONTROL)).id) == {
        "party": "required"
    }


async def test_a_control_account_is_filled_by_its_own_subledger(books: Books) -> None:
    cases: list[tuple[dict[str, Any], str, ErrorCode]] = [
        ({"subledger_kind": "party"}, "/posting_policy", ErrorCode.VALIDATION_INVALID),
        ({"subledger_kind": "partyy", **CONTROL}, "/subledger_kind", ErrorCode.REFERENCE_NOT_FOUND),
        (
            {"subledger_kind": "party", "posting_policy": "subledger_only", "allowed_source_modules": ["pos"]},
            "/allowed_source_modules", ErrorCode.VALIDATION_INVALID,
        ),
    ]  # fmt: skip
    for values, pointer, code in cases:
        with pytest.raises(ProblemError) as caught:
            await made(books, "1244", **values)
        assert [(e.pointer, e.code) for e in fields(caught.value)] == [(pointer, code)], values
    receivable = books.account("1201")
    refused = await change(books, receivable, posting_policy="open")
    assert [e.pointer for e in fields(refused)] == ["/posting_policy"]
    refused = await change(books, receivable, allowed_source_modules=["sales"])
    assert [e.pointer for e in fields(refused)] == ["/allowed_source_modules"]


# ---------------------------------------------------------------- حساب ارزی


@pytest.mark.inv("INV-LED-35")
async def test_inv_led_35_only_monetary_items_are_revalued(books: Books) -> None:
    monetary = {"currency_policy": "any", "revalue_fx": True}
    for code, values in (
        ("7240", {}),  # هزینه
        ("5140", {}),  # سرمایه
        ("2140", {"tags": ["bs.nca.ppe_cost"]}),
        ("1540", {"tags": ["bs.ca.prepayments"]}),
        ("3240", {"tags": ["bs.cl.advances"]}),
    ):
        with pytest.raises(ProblemError) as caught:
            await made(books, code, **monetary, **values)
        assert [e.pointer for e in fields(caught.value)] == ["/revalue_fx"], code
    assert (await made(books, "1140", **monetary)).revalue_fx
    assert (await made(books, "3241", tags=["bs.cl.loans"], **monetary)).revalue_fx


@pytest.mark.inv("INV-LED-35")
async def test_inv_led_35_a_foreign_balance_is_never_left_behind(books: Books) -> None:
    """حساب خاموش یا بیرون از تسعیر، ماندهٔ ارزی‌اش را با نرخ روز ثبت در ترازنامه نگه می‌داشت."""
    account = (await made(books, "1140", currency_policy="any", revalue_fx=True)).id
    contra = (await made(books, "6240", tags=["pl.other_nonop"], currency_policy="any")).id
    books.post(NOWRUZ_1405, [(account, 100, 0), (contra, 0, 100)], currency="USD", rate=1_000_000)
    books.post(NOWRUZ_1405, [(account, 5, 0), (contra, 0, 5)], currency="EUR", rate=1_200_000)
    books.post(NOWRUZ_1405, [(account, 0, 5), (contra, 5, 0)], currency="EUR", rate=1_200_000)  # تسویه شد
    for values in ({"is_active": False}, {"revalue_fx": False}):
        refused = await change(books, account, **values)
        assert refused is not None, values
        assert (refused.code, refused.params) == (
            ErrorCode.LEDGER_ACCOUNT_HAS_FX_BALANCE, {"currencies": ["USD"]},
        )  # fmt: skip
    books.post(NOWRUZ_1405, [(account, 0, 100), (contra, 100, 0)], currency="USD", rate=1_100_000)
    refused = await change(books, account, is_active=False)  # دلار صفر است ولی سود تسعیرش هنوز شناسایی نشده
    assert refused is not None
    assert refused.params == {"currencies": ["USD"]}
    books.post(NOWRUZ_1405, [(account, 1, 0), (contra, 0, 1)], currency="USD", rate=10_000_001)
    books.post(NOWRUZ_1405, [(account, 0, 1), (contra, 1, 0)], currency="USD", rate=1)
    assert await change(books, account, is_active=False) is None


@pytest.mark.inv("INV-LED-35")
async def test_inv_led_35_a_running_posting_counts(books: Books, running: psycopg.Connection[dict[str, Any]]) -> None:
    account = (await made(books, "1140", currency_policy="any", revalue_fx=True)).id
    contra = (await made(books, "6240", tags=["pl.other_nonop"], currency_policy="any")).id
    books.post(NOWRUZ_1405, [(account, 100, 0), (contra, 0, 100)], currency="USD", rate=1_000_000, conn=running)
    refused = await behind(books, change(books, account, is_active=False), running.commit)
    assert refused is not None
    assert refused.code is ErrorCode.LEDGER_ACCOUNT_HAS_FX_BALANCE


@pytest.mark.inv("INV-LED-35")
@pytest.mark.inv("INV-LED-39")
async def test_inv_led_35_a_merged_value_is_revalued_once(books: Books) -> None:
    """پس از ادغام، ماندهٔ ارزی بازنده و برنده یک ردیف تسعیر است، نه ردیفی روی تفصیلی خاموش."""
    account = (await made(books, "1140", currency_policy="any", revalue_fx=True)).id
    contra = (await made(books, "6240", tags=["pl.other_nonop"], currency_policy="any")).id
    values = []
    async with books.write() as uow:
        for code in ("C-1", "C-2"):
            command = DimensionValueCreate(type_id=books.dimension_type("cost_center"), code=code, name=f"مرکز {code}")
            values.append(await DIMENSIONS.create_value(uow, command))
        await ACCOUNTS.set_dimension_rules(uow, account, {"cost_center": "required"})
    loser, winner = values
    for value, amount in ((loser, 100), (winner, 50)):
        lines = [(account, amount, 0), (contra, 0, amount)]
        books.post(NOWRUZ_1405, lines, currency="USD", rate=1_000_000, dimensions={account: {"dim2": value}})
    async with books.write() as uow:
        await DIMENSIONS.merge(uow, loser, winner)
    [rate_type] = books.rows("SELECT id FROM ledger.rate_type WHERE tenant_id = %s AND is_default", books.tenant.id)
    books.rows(
        "INSERT INTO ledger.exchange_rate (tenant_id, rate_type_id, currency, base_currency, rate_date, rate, source)"
        " VALUES (%s, %s, 'USD', 'IRR', %s, 1100000, 'manual') RETURNING id",
        books.tenant.id, rate_type["id"], NOWRUZ_1405,
    )  # fmt: skip
    found = books.rows(
        "SELECT dim2_id, balance_txn, delta_base FROM ledger.fx_revaluation_preview(%s, %s, %s)",
        books.company_id, NOWRUZ_1405, rate_type["id"],
    )  # fmt: skip
    assert [(row["dim2_id"], row["balance_txn"], row["delta_base"]) for row in found] == [
        (winner, Decimal(150), Decimal(15_000_000))
    ]


# ---------------------------------------------------------------- حساب ویژه و نوع حساب


@pytest.mark.inv("INV-LED-36")
async def test_inv_led_36_the_opening_balance_has_its_own_account(books: Books) -> None:
    """بستن افتتاحیه ماندهٔ همین نقش را می‌سنجد؛ با حساب دیگری، افتتاحیهٔ نامتوازن بی‌خبر می‌ماند."""
    clearing = books.account("1304")
    refused = await change(books, clearing, role="SUSPENSE_2")
    assert refused is not None
    assert (refused.code, refused.params) == (ErrorCode.LEDGER_ACCOUNT_MAPPED, {"keys": [CLEARING]})
    [rule] = books.rows(
        "SELECT id, row_version FROM ledger.posting_rule WHERE company_id = %s AND posting_key = %s",
        books.company_id, CLEARING,
    )  # fmt: skip
    async with books.write() as uow:
        patch = PostingRulePatch(account_id=books.account("1305"))
        refused = await refusal(uow, MAPPING.update_rule(uow, rule["id"], patch, rule["row_version"]))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_MAPPING_ACCOUNT_ROLE_REQUIRED
        assert refused.params == {"key": CLEARING, "role": "OPENING_BALANCE_CLEARING"}
        assert [e.pointer for e in fields(refused)] == ["/account_id"]
    assert (await change(books, books.account("1305"), role="SUSPENSE_2")) is None  # نقش بی نگاشت آزاد است


def old_root(books: Books, code: str) -> UUID:
    """حساب ثبتی سطح یک که از پیش در داده بوده است؛ تنها حسابی که نوعش بی والد عوض می‌شود."""
    [row] = books.rows(
        "INSERT INTO ledger.account (tenant_id, company_id, level, code, name, kind, account_type, nature, tags)"
        " VALUES (%s, %s, 1, %s, 'حساب قدیمی', 'posting', 'income', 'credit', '{pl.revenue}') RETURNING id",
        books.tenant.id, books.company_id, code,
    )  # fmt: skip
    found: UUID = row["id"]
    return found


@pytest.mark.inv("INV-LED-36")
async def test_inv_led_36_the_type_of_a_mapped_account_is_kept(books: Books) -> None:
    """قاعدهٔ شرط‌دار هم مقصد است: فروش اینترنتی به حسابی که هزینه شده نمی‌رود."""
    old = old_root(books, "9")
    async with books.write() as uow:
        rule = PostingRuleIn(posting_key=REVENUE, account_id=old, conditions={"attr:channel": "web"})
        created = await MAPPING.create_rule(uow, books.company_id, rule)
    refused = await change(books, old, account_type="expense", tags=["pl.opex"])
    assert refused is not None
    assert (refused.code, refused.params) == (ErrorCode.LEDGER_ACCOUNT_MAPPED, {"keys": [REVENUE]})
    async with books.write() as uow:
        await MAPPING.delete_rule(uow, created.id, created.row_version)
    assert await change(books, old, account_type="expense", tags=["pl.opex"]) is None


@pytest.mark.inv("INV-LED-36")
async def test_inv_led_36_a_rule_and_the_type_of_its_account(books: Books) -> None:
    """یکی قاعده را می‌سازد و دیگری همان لحظه نوع حساب را عوض می‌کند: هر دو با هم ممکن نیست."""
    old = old_root(books, "9")

    async def one(index: int) -> object:
        async with books.write() as uow:
            if index == 0:
                rule = PostingRuleIn(posting_key=REVENUE, account_id=old, conditions={"attr:channel": "web"})
                return await MAPPING.create_rule(uow, books.company_id, rule)
            return await ACCOUNTS.update(uow, old, AccountUpdate(account_type="expense", tags=["pl.opex"]), 1)

    results = await race(2, one)
    assert len(failures(results)) == 1
    mapped = books.rows("SELECT 1 FROM ledger.posting_rule WHERE account_id = %s", old)
    assert (books.account_row(old)["account_type"] == "income") == bool(mapped)
