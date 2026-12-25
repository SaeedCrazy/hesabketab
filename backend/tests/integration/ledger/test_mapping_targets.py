"""آنچه قاعدهٔ نگاشت به آن اشاره می‌کند زنده و درست می‌ماند: تفصیلی پیش‌فرض، شعبه، و روزهای گذشتهٔ سال باز (INV-LED-50)."""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support.concurrency import failures, race
from tests.support.http import EdgeUnderTest
from tests.support.ledger import END_1405, NOWRUZ_1405, RENT, SALES, Books, add_company, fields, refusal, version

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.accounts import AccountService, AccountUpdate
from hesabketab.ledger.api.calendar import FiscalCalendarService
from hesabketab.ledger.api.dimensions import DimensionService, DimensionValueCreate, DimensionValuePatch
from hesabketab.ledger.api.mapping import MappingService, PostingRuleIn, PostingRuleOut, PostingRulePatch

pytestmark = pytest.mark.db
ACCOUNTS = AccountService()
DIMENSIONS = DimensionService()
MAPPING = MappingService()
EXPENSE = "purchase.expense"
REVENUE = "sales.revenue"
TODAY = date(2026, 11, 22)


async def center(books: Books, code: str, *, is_group: bool = False) -> UUID:
    type_id = books.dimension_type("cost_center")
    value = DimensionValueCreate(type_id=type_id, code=code, name=code, is_group=is_group)
    async with books.write() as uow:
        return await DIMENSIONS.create_value(uow, value)


async def switch(books: Books, value_id: UUID, *, on: bool) -> None:
    async with books.write() as uow:
        now = await DIMENSIONS.get_value(uow, value_id)
        await DIMENSIONS.update_value(uow, value_id, DimensionValuePatch(is_active=on), now.row_version)


async def merge(books: Books, loser: UUID, winner: UUID) -> None:
    async with books.write() as uow:
        await DIMENSIONS.merge(uow, loser, winner)


async def add(books: Books, **values: Any) -> PostingRuleOut:
    async with books.write() as uow:
        rule = {"posting_key": EXPENSE, "account_id": books.account(RENT), "conditions": {"attr:kind": "food"}}
        return await MAPPING.create_rule(uow, books.company_id, PostingRuleIn.model_validate(rule | values))


async def patch(books: Books, rule_id: UUID, **values: Any) -> PostingRuleOut:
    async with books.write() as uow:
        now = await MAPPING.get_rule(uow, rule_id)
        return await MAPPING.update_rule(uow, rule_id, PostingRulePatch(**values), now.row_version)


def default_rule(books: Books, key: str = REVENUE) -> dict[str, Any]:
    [row] = books.rows(
        "SELECT * FROM ledger.posting_rule WHERE company_id = %s AND posting_key = %s AND conditions = '{}'",
        books.company_id, key,
    )  # fmt: skip
    return row


def broken(books: Books, sql: str, *params: Any) -> None:
    """دادهٔ قدیمی یا بازگردانی ناقص؛ هیچ راه برنامه به آن نمی‌رسد، پس تریگرها خاموش‌اند."""
    with books.db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(sql, params)


# ---------------------------------------------------------------- تفصیلی پیش‌فرض


@pytest.mark.inv("INV-LED-50")
async def test_inv_led_50_a_rule_comes_back_with_a_live_default(books: Books) -> None:
    """قاعدهٔ خاموش مانع خاموش کردن تفصیلی نیست؛ پس روشن شدنش باید تفصیلی را دوباره بسنجد."""
    value = await center(books, "C-1")
    rule = await add(books, dimension_defaults={"cost_center": value})
    with pytest.raises(ProblemError) as caught:
        await switch(books, value, on=False)
    assert caught.value.code is ErrorCode.LEDGER_DIMENSION_MAPPED
    await patch(books, rule.id, is_active=False)
    await switch(books, value, on=False)
    with pytest.raises(ProblemError) as caught:
        await patch(books, rule.id, is_active=True)
    assert [e.pointer for e in fields(caught.value)] == ["/dimension_defaults/cost_center"]
    await patch(books, rule.id, note="یادداشت قاعدهٔ خاموش آزاد است")
    await switch(books, value, on=True)
    assert (await patch(books, rule.id, is_active=True)).is_active


@pytest.mark.inv("INV-LED-50")
async def test_inv_led_50_a_rule_comes_back_with_a_live_condition(books: Books) -> None:
    """مقدار شرط قاعدهٔ خاموش می‌تواند ادغام شود؛ روشن شدن یا جانشین گرفتنش با همان شرط، قاعده‌ای بی‌اثر می‌ساخت."""
    value, winner = await center(books, "C-1"), await center(books, "C-2")
    rule = await add(books, conditions={"dim:cost_center": str(value)})
    await patch(books, rule.id, is_active=False)
    async with books.write() as uow:
        await DIMENSIONS.merge_own(uow, value, winner)
    changes: list[dict[str, Any]] = [
        {"is_active": True}, {"valid_to": NOWRUZ_1405, "successor_account_id": books.account(RENT)},
    ]  # fmt: skip
    for change in changes:
        with pytest.raises(ProblemError) as caught:
            await patch(books, rule.id, **change)
        assert [e.pointer for e in fields(caught.value)] == ["/conditions/dim:cost_center"], change
    changed = await patch(books, rule.id, is_active=True, conditions={"dim:cost_center": str(winner)})
    assert changed.is_active


async def test_a_merge_and_a_new_rule_see_each_other(books: Books) -> None:
    """ادغام و ساخت قاعده برای همان مقدار با هم: فقط یکی می‌ماند، پس قاعدهٔ بی‌اثر پیدا نمی‌شود."""
    for round_no in range(5):
        value, winner = await center(books, f"R{round_no}a"), await center(books, f"R{round_no}b")

        async def one(turn: int, loser: UUID = value, into: UUID = winner, name: str = f"k{round_no}") -> None:
            if turn == 0:
                async with books.write() as uow:
                    await DIMENSIONS.merge_own(uow, loser, into)
            else:
                await add(books, conditions={"dim:cost_center": str(loser), "attr:kind": name})

        problems = failures(await race(2, one))
        assert len(problems) == 1
        assert isinstance(problems[0], ProblemError)


@pytest.mark.inv("INV-LED-50")
async def test_inv_led_50_a_successor_needs_a_live_default(books: Books) -> None:
    value = await center(books, "C-1")
    rule = default_rule(books, EXPENSE)
    await patch(books, rule["id"], dimension_defaults={"cost_center": value})
    broken(books, "UPDATE ledger.dimension_value SET is_active = false WHERE id = %s", value)
    with pytest.raises(ProblemError) as caught:
        await patch(books, rule["id"], valid_to=END_1405, successor_account_id=books.account(RENT))
    assert [e.pointer for e in fields(caught.value)] == ["/dimension_defaults/cost_center"]


@pytest.mark.inv("INV-LED-50")
async def test_inv_led_50_a_rule_and_its_default_at_the_same_time(books: Books) -> None:
    """یکی قاعده را می‌سازد و دیگری همان لحظه تفصیلی‌اش را خاموش می‌کند."""
    for turn in range(5):
        value = await center(books, f"C-{turn}")

        async def one(index: int, value: UUID = value, turn: int = turn) -> None:
            if index == 0:
                await add(books, dimension_defaults={"cost_center": value}, conditions={"attr:kind": f"k{turn}"})
            else:
                await switch(books, value, on=False)

        results = await race(2, one)
        assert len(failures(results)) == 1, results
    dead = (
        "SELECT 1 FROM ledger.posting_rule r JOIN ledger.dimension_value v"
        " ON v.id::text = r.dimension_defaults ->> 'cost_center' WHERE r.company_id = %s AND r.is_active"
        " AND NOT v.is_active"
    )
    assert books.rows(dead, books.company_id) == []


@pytest.mark.inv("INV-LED-39")
@pytest.mark.inv("INV-LED-50")
async def test_inv_led_39_the_winner_of_a_default_stays_alive(books: Books) -> None:
    """قاعده نام بازنده را نگه می‌دارد و سند به برنده می‌رود؛ پس برنده هم پیش‌فرض نگاشت است."""
    loser, winner, third = [await center(books, code) for code in ("L", "W", "X")]
    await add(books, dimension_defaults={"cost_center": loser})
    await switch(books, winner, on=False)
    with pytest.raises(ProblemError):
        await merge(books, loser, winner)
    await switch(books, winner, on=True)
    await merge(books, loser, winner)
    with pytest.raises(ProblemError) as caught:
        await switch(books, winner, on=False)
    assert (caught.value.code, caught.value.params) == (ErrorCode.LEDGER_DIMENSION_MAPPED, {"keys": [EXPENSE]})
    await switch(books, third, on=False)
    async with books.read() as uow:
        assert await MAPPING.readiness(uow, books.company_id) == []


# ---------------------------------------------------------------- شرط‌ها


async def test_a_condition_names_something_of_this_company(books: Books) -> None:
    """شرطی که هیچ سندی با آن نمی‌خواند، بی‌صدا هیچ‌وقت به کار نمی‌آمد و کاربر گمان می‌کرد نگاشتش درست است."""
    value, elsewhere = await center(books, "C-1"), add_company(books.db, books.tenant)
    group, merged = await center(books, "C-2", is_group=True), await center(books, "C-3")
    await merge(books, merged, value)
    [other_branch] = books.rows(
        "INSERT INTO core.branch (tenant_id, company_id, code, name) VALUES (%s, %s, 'x', 'شعبهٔ دیگر')"
        " RETURNING id",
        books.tenant.id, elsewhere,
    )  # fmt: skip
    branch = str(books.tenant.branch_id)
    cases: list[dict[str, Any]] = [
        {"branch": "مرکزی"}, {"branch": str(uuid4())}, {"branch": str(other_branch["id"])},
        {"branch": [branch, str(uuid4())]}, {"currency": "XXZ"}, {"dim:cost_center": "C-1"},
        {"dim:cost_center": str(uuid4())}, {"dim:no_such_type": str(value)}, {"dim:party": str(value)},
        {"dim:cost_center": str(group)}, {"dim:cost_center": str(merged)},
    ]  # fmt: skip
    for conditions in cases:
        with pytest.raises(ProblemError) as caught:
            await add(books, conditions=conditions)
        [name] = conditions
        assert [(e.pointer, e.code) for e in fields(caught.value)] == [
            (f"/conditions/{name}", ErrorCode.REFERENCE_NOT_FOUND)
        ], conditions
    rule = await add(books, conditions={"branch": branch, "currency": "USD", "dim:cost_center": str(value)})
    with pytest.raises(ProblemError) as caught:
        await patch(books, rule.id, conditions={"branch": "main"})
    assert [e.pointer for e in fields(caught.value)] == ["/conditions/branch"]
    async with books.read() as uow:
        attributes = {"branch": branch, "currency": "USD", "dim:cost_center": str(value)}
        found = await MAPPING.resolve(uow, books.company_id, EXPENSE, NOWRUZ_1405, attributes)
        assert found.account_id == books.account(RENT)


# ---------------------------------------------------------------- روزهای گذشتهٔ سال باز


@pytest.mark.inv("INV-LED-50")
async def test_inv_led_50_the_open_year_is_mapped_from_its_first_day(books: Books) -> None:
    """امروز آذر است ولی سند فروردین هنوز ثبت می‌شود: قاعده‌ای که از امروز آغاز شود شرکت را آماده نمی‌کند."""
    broken(books, "UPDATE ledger.posting_rule SET valid_from = %s WHERE id = %s", TODAY, default_rule(books)["id"])
    async with books.write() as uow:
        [task] = await MAPPING.readiness(uow, books.company_id)
        assert (task.posting_key, task.problem, task.detail) == (REVENUE, "unmapped", NOWRUZ_1405.isoformat())
        [gap] = await MAPPING.coverage(uow, books.company_id, keys=[REVENUE])
        assert gap.posting_key == REVENUE
        assert await MAPPING.readiness(uow, books.company_id, on=TODAY) == []
    broken(books, "UPDATE ledger.company_config SET mapped_modules = '{}' WHERE company_id = %s", books.company_id)
    async with books.write() as uow:
        refused = await refusal(uow, MAPPING.enable_module(uow, books.company_id, "sales"))
        assert refused is not None
        assert refused.params["keys"] == [REVENUE]


@pytest.mark.inv("INV-LED-50")
async def test_inv_led_50_an_account_of_a_past_day_stays_active(books: Books) -> None:
    """قاعده‌ای که خرداد پایان گرفته هنوز مقصد سندهای بهار است؛ حسابش تا پایان سال روشن می‌ماند."""
    rule, sales = default_rule(books), books.account(SALES)
    for other in books.rows("SELECT id FROM ledger.posting_rule WHERE account_id = %s AND id <> %s", sales, rule["id"]):
        await patch(books, other["id"], account_id=books.account("6102"))
    await patch(books, rule["id"], valid_to=date(2026, 6, 21), successor_account_id=books.account("6102"))
    async with books.write() as uow:
        refused = await refusal(uow, ACCOUNTS.update(uow, sales, AccountUpdate(is_active=False), 1))
        assert refused is not None
        assert (refused.code, refused.params) == (ErrorCode.LEDGER_ACCOUNT_MAPPED, {"keys": [REVENUE]})
    books.finalize(None, status="closed")
    async with books.write() as uow:
        assert not (await ACCOUNTS.update(uow, sales, AccountUpdate(is_active=False), 1)).is_active


# ---------------------------------------------------------------- پاسخ HTTP


@pytest.mark.inv("INV-LED-50")
async def test_inv_led_50_the_refusal_says_what_to_do(books: Books, edge: EdgeUnderTest) -> None:
    """صفحه از خود خطا می‌سازد: چه کلیدی، چه عیبی و کدام حساب پیشنهاد می‌شود (۰۳ §۵-۱۶)."""
    owner = await edge.client(books.tenant.owner)
    root, rule = "/api/v1/ledger", default_rule(books)
    refused = await owner.delete(f"{root}/posting-rules/{rule['id']}", headers=version(rule))
    assert (refused.status_code, refused.json()["code"]) == (409, "ledger.mapping.setup_required")
    params = refused.json()["params"]
    assert params["keys"] == [REVENUE]
    [task] = params["tasks"]
    assert (task["posting_key"], task["problem"], task["suggested_account_code"]) == (REVENUE, "unmapped", SALES)
    off = "UPDATE ledger.account SET is_active = false WHERE company_id = %s AND code = %s"
    broken(books, off, books.company_id, SALES)
    ready = await owner.get(f"{root}/companies/{books.company_id}/mapping/readiness")
    problems = {(t["posting_key"], t["problem"], t["detail"]) for t in ready.json()["tasks"]}
    assert (REVENUE, "account_inactive", SALES) in problems


@pytest.mark.inv("INV-LED-50")
async def test_inv_led_50_today_counts_before_the_next_year_opens(books: Books) -> None:
    """سال جاری بسته شده و فقط سال بعد باز است: قاعدهٔ امروز هنوز زنده است و حسابش خاموش نمی‌شود."""
    rent, rule = books.account("7209"), default_rule(books, EXPENSE)
    for other in books.rows("SELECT id FROM ledger.posting_rule WHERE account_id = %s AND id <> %s", rent, rule["id"]):
        await patch(books, other["id"], account_id=books.account(RENT))
    await patch(books, rule["id"], account_id=rent)
    await patch(books, rule["id"], valid_to=END_1405, successor_account_id=books.account(RENT))
    async with books.write() as uow:
        await FiscalCalendarService().create_year(
            uow, books.company_id, code="1406", start=date(2027, 3, 21), end=date(2028, 3, 19), scheme="jalali_month"
        )
    broken(books, "UPDATE ledger.fiscal_year SET status = 'closed' WHERE company_id = %s AND code = '1405'",
           books.company_id)  # fmt: skip
    async with books.write() as uow:
        now = books.account_row(rent)["row_version"]
        refused = await refusal(uow, ACCOUNTS.update(uow, rent, AccountUpdate(is_active=False), now))
        assert refused is not None
        assert refused.params == {"keys": [EXPENSE]}
