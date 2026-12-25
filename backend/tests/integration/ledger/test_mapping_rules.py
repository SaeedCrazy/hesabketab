"""قاعده‌های نگاشت: حل حساب، پایان بی‌جانشین، جانشین، نوع حساب و دو نفر هم‌زمان (INV-LED-36، INV-LED-50)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support.concurrency import failures, race
from tests.support.ledger import END_1405, NOWRUZ_1405, RENT, SALES, Books, add_company, fields, refusal

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.accounts import AccountService, AccountUpdate
from hesabketab.ledger.api.mapping import (
    MappingResolveIn,
    MappingResolveOut,
    MappingService,
    PostingRuleIn,
    PostingRuleOut,
    PostingRulePatch,
)

pytestmark = pytest.mark.db
MAPPING = MappingService()
SERVICE = "6102"
REVENUE = "sales.revenue"


def default_rule(books: Books, key: str) -> dict[str, Any]:
    [row] = books.rows(
        "SELECT * FROM ledger.posting_rule WHERE company_id = %s AND posting_key = %s AND conditions = '{}'"
        " AND is_active",
        books.company_id, key,
    )  # fmt: skip
    return row


def defaults(books: Books) -> list[dict[str, Any]]:
    """قاعده‌های بی‌شرط فروش."""
    return books.rows(
        "SELECT * FROM ledger.posting_rule WHERE company_id = %s AND posting_key = %s AND conditions = '{}'",
        books.company_id, REVENUE,
    )  # fmt: skip


async def add(books: Books, key: str, account: str, **values: Any) -> PostingRuleOut:
    async with books.write() as uow:
        rule = PostingRuleIn(posting_key=key, account_id=books.account(account), **values)
        return await MAPPING.create_rule(uow, books.company_id, rule)


async def patch(books: Books, rule_id: UUID, version: int, **values: Any) -> PostingRuleOut:
    async with books.write() as uow:
        return await MAPPING.update_rule(uow, rule_id, PostingRulePatch(**values), version)


async def account_for(books: Books, key: str, on: date = NOWRUZ_1405, **attributes: str) -> str:
    async with books.read() as uow:
        found = await MAPPING.explain(
            uow, books.company_id, MappingResolveIn(posting_key=key, on=on, attributes=attributes)
        )
    assert isinstance(found, MappingResolveOut)
    return found.account_code


# ---------------------------------------------------------------- حل حساب


@pytest.mark.inv("INV-LED-36")
async def test_inv_led_36_the_more_exact_rule_wins(books: Books) -> None:
    branch = str(books.tenant.branch_id)
    await add(books, REVENUE, SERVICE, conditions={"branch": branch})
    await add(books, REVENUE, "6105", conditions={"branch": branch, "attr:channel": "web"})
    assert await account_for(books, REVENUE) == SALES
    assert await account_for(books, REVENUE, branch=branch) == SERVICE
    async with books.read() as uow:
        found = await MAPPING.resolve(
            uow, books.company_id, REVENUE, NOWRUZ_1405, {"branch": branch, "attr:channel": "web"}
        )
        assert found.account_id == books.account("6105")
        found = await MAPPING.resolve(
            uow, books.company_id, REVENUE, NOWRUZ_1405, {"branch": str(uuid4()), "attr:channel": "web"}
        )
        assert found.account_id == books.account(SALES)


@pytest.mark.inv("INV-LED-36")
async def test_inv_led_36_two_rules_of_one_rank_are_an_error(books: Books) -> None:
    """نه «اولی که پیدا شد»: خطا نام کلید و هر دو قاعده را می‌گوید؛ اولویت صریح گره را باز می‌کند."""
    one = await add(books, REVENUE, SERVICE, conditions={"attr:channel": "web"})
    two = await add(books, REVENUE, "6105", conditions={"attr:season": "nowruz"})
    attributes = {"attr:channel": "web", "attr:season": "nowruz"}
    async with books.write() as uow:
        refused = await refusal(uow, MAPPING.resolve(uow, books.company_id, REVENUE, NOWRUZ_1405, attributes))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_MAPPING_AMBIGUOUS
        assert refused.params["key"] == REVENUE
    await patch(books, two.id, two.row_version, priority=one.priority + 1)
    async with books.read() as uow:
        found = await MAPPING.resolve(uow, books.company_id, REVENUE, NOWRUZ_1405, attributes)
        assert found.account_id == books.account(SERVICE)  # عدد کمتر جلوتر است


async def test_the_same_rule_is_not_kept_twice(books: Books) -> None:
    results = await race(3, lambda _: add(books, REVENUE, SERVICE, conditions={"attr:channel": "web"}))
    assert {e.code for e in failures(results) if isinstance(e, ProblemError)} == {
        ErrorCode.LEDGER_MAPPING_DUPLICATE_RULE
    }
    assert len(failures(results)) == 2


async def test_a_day_without_a_rule_is_an_error(books: Books) -> None:
    """کلیدی که قاعده‌اش از فردا آغاز می‌شود امروز حساب ندارد؛ پیش‌فرض بی‌صدا نیست."""
    async with books.write() as uow:
        for key, on in ((REVENUE, NOWRUZ_1405), ("no.such.key", NOWRUZ_1405)):
            company = add_company(books.db, books.tenant)
            refused = await refusal(uow, MAPPING.resolve(uow, company, key, on, {}))
            assert refused is not None
            assert refused.code in {ErrorCode.LEDGER_MAPPING_MISSING, ErrorCode.REFERENCE_NOT_FOUND}


# ---------------------------------------------------------------- پایان و جانشین


async def test_a_rule_does_not_end_without_a_successor(books: Books) -> None:
    rule = default_rule(books, REVENUE)
    async with books.write() as uow:
        attempts = (
            MAPPING.update_rule(uow, rule["id"], PostingRulePatch(valid_to=END_1405), rule["row_version"]),
            MAPPING.update_rule(uow, rule["id"], PostingRulePatch(is_active=False), rule["row_version"]),
            MAPPING.update_rule(
                uow, rule["id"], PostingRulePatch(conditions={"attr:channel": "web"}), rule["row_version"]
            ),
            MAPPING.update_rule(uow, rule["id"], PostingRulePatch(valid_from=END_1405), rule["row_version"]),
            MAPPING.delete_rule(uow, rule["id"], rule["row_version"]),
        )
        for attempt in attempts:
            refused = await refusal(uow, attempt)
            assert refused is not None
            assert (refused.code, refused.params["keys"]) == (ErrorCode.LEDGER_MAPPING_SETUP_REQUIRED, [REVENUE])
    assert default_rule(books, REVENUE)["valid_to"] == date(9999, 12, 31)


async def test_a_successor_takes_over_the_next_day(books: Books) -> None:
    """از سال بعد فروش به حساب دیگری می‌رود؛ سند هر روز حساب همان روز را می‌گیرد، حتی سند گذشته‌تاریخ."""
    rule = default_rule(books, REVENUE)
    ended = await patch(
        books, rule["id"], rule["row_version"], valid_to=END_1405, successor_account_id=books.account(SERVICE)
    )
    assert ended.valid_to == END_1405
    assert await account_for(books, REVENUE, END_1405) == SALES
    assert await account_for(books, REVENUE, END_1405 + timedelta(days=1)) == SERVICE
    assert len(books.audits("ledger.posting_rule.created")) == 1
    async with books.read() as uow:
        assert await MAPPING.readiness(uow, books.company_id) == []


@pytest.mark.inv("INV-LED-50")
async def test_inv_led_50_two_people_remove_the_two_defaults(books: Books) -> None:
    """یک کلید دو قاعدهٔ بی‌شرط دارد و حذف هر کدام به‌تنهایی مجاز است؛ هم‌زمان، دومی حذف یکم را می‌بیند و رد می‌شود."""
    for _ in range(3):
        spare = await add(books, REVENUE, SERVICE, priority=200)
        first = next(r for r in defaults(books) if r["id"] != spare.id)
        pair = [(first["id"], first["row_version"]), (spare.id, spare.row_version)]

        async def one(index: int, rules: list[tuple[UUID, int]] = pair) -> None:
            async with books.write() as uow:
                await MAPPING.delete_rule(uow, *rules[index])

        [refused] = failures(await race(2, one))
        assert isinstance(refused, ProblemError)
        assert (refused.code, refused.params["keys"]) == (ErrorCode.LEDGER_MAPPING_SETUP_REQUIRED, [REVENUE])
        [left] = defaults(books)
        await patch(books, left["id"], left["row_version"], priority=100)


async def test_two_people_change_the_same_rule(books: Books) -> None:
    rule = default_rule(books, REVENUE)
    targets = [books.account(SERVICE), books.account("6105"), books.account("6106")]
    results = await race(3, lambda i: patch(books, rule["id"], rule["row_version"], account_id=targets[i]))
    codes = {e.code for e in failures(results) if isinstance(e, ProblemError)}
    assert (len(failures(results)), codes) == (2, {ErrorCode.CONCURRENCY_STALE})


@pytest.mark.inv("INV-LED-50")
async def test_inv_led_50_a_rule_and_its_account_change_together(books: Books) -> None:
    """یکی فروش را به حساب خدمات می‌برد و دیگری همان لحظه حساب خدمات را خاموش می‌کند."""
    rule, service = default_rule(books, REVENUE), books.account(SERVICE)
    for other in books.rows("SELECT * FROM ledger.posting_rule WHERE account_id = %s", service):
        await patch(books, other["id"], other["row_version"], account_id=books.account("6105"))

    async def one(index: int) -> object:
        if index == 0:
            return await patch(books, rule["id"], rule["row_version"], account_id=service)
        async with books.write() as uow:
            return await AccountService().update(uow, service, AccountUpdate(is_active=False), 1)

    results = await race(2, one)
    assert len(failures(results)) == 1
    async with books.read() as uow:
        assert await MAPPING.readiness(uow, books.company_id) == []


# ---------------------------------------------------------------- مقصد نادرست


async def test_a_wrong_target_is_named(books: Books) -> None:
    other = Books(books.db, books.tenant, add_company(books.db, books.tenant))
    async with other.write() as uow:
        await AccountService().apply_template(uow, other.company_id, "ir.general", 1)
    cases: list[tuple[dict[str, Any], ErrorCode, str | None]] = [
        ({"account_id": books.account(RENT)}, ErrorCode.LEDGER_MAPPING_ACCOUNT_TYPE_MISMATCH, None),
        ({"account_id": books.account("61")}, ErrorCode.LEDGER_ACCOUNT_NOT_POSTABLE, "/account_id"),
        ({"account_id": other.account(SALES)}, ErrorCode.REFERENCE_NOT_FOUND, "/account_id"),
        ({"posting_key": "sales.revenu"}, ErrorCode.REFERENCE_NOT_FOUND, "/posting_key"),
        ({"valid_from": END_1405, "valid_to": NOWRUZ_1405}, ErrorCode.VALIDATION_RANGE, "/valid_to"),
        (
            {"dimension_defaults": {"cost_center": uuid4()}},
            ErrorCode.REFERENCE_NOT_FOUND, "/dimension_defaults/cost_center",
        ),
    ]  # fmt: skip
    async with books.write() as uow:
        for values, code, pointer in cases:
            command = {
                "posting_key": REVENUE,
                "account_id": books.account(SERVICE),
                "conditions": {"attr:channel": "web"},
            }
            refused = await refusal(
                uow, MAPPING.create_rule(uow, books.company_id, PostingRuleIn.model_validate(command | values))
            )
            assert refused is not None, values
            if pointer is None:
                assert (refused.code, refused.params) == (code, {"key": REVENUE})
            else:
                assert [(e.pointer, e.code) for e in fields(refused)] == [(pointer, code)]


async def test_a_change_of_a_rule_is_told_and_recorded(books: Books) -> None:
    rule = default_rule(books, REVENUE)
    await patch(books, rule["id"], rule["row_version"], account_id=books.account(SERVICE), note="خدمات جدا شد")
    [event] = [e["payload"] for e in books.events("ledger.mapping.changed")][-1:]
    assert event == {"company_id": str(books.company_id), "posting_key": REVENUE}
    [audit] = books.audits("ledger.posting_rule.updated", rule["id"])
    assert audit["details"]["changes"]["account_id"] == [str(books.account(SALES)), str(books.account(SERVICE))]
