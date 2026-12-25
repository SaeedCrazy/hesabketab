"""نوع و مقدار تفصیلی: جایگاه، قاعدهٔ حساب، سلسله‌مراتب، ادغام و هم‌زمانی (INV-LED-14، INV-LED-15، INV-LED-39)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from tests.support.concurrency import failures, race
from tests.support.ledger import NOWRUZ_1405, RENT, SALES, Books, add_company, fields, refusal

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.accounts import AccountService
from hesabketab.ledger.api.dimensions import (
    DimensionService,
    DimensionTypeIn,
    DimensionTypeOut,
    DimensionTypePatch,
    DimensionValueCreate,
    DimensionValueOut,
    DimensionValuePatch,
)
from hesabketab.ledger.api.mapping import MappingService, PostingRuleIn

pytestmark = pytest.mark.db
ACCOUNTS = AccountService()
DIMENSIONS = DimensionService()
MAPPING = MappingService()


async def center(books: Books, code: str, type_code: str = "cost_center", **values: Any) -> DimensionValueOut:
    type_id = books.dimension_type(type_code)
    async with books.write() as uow:
        command = DimensionValueCreate(type_id=type_id, code=code, name=f"مرکز {code}", **values)
        return await DIMENSIONS.get_value(uow, await DIMENSIONS.create_value(uow, command))


async def own_type(books: Books, code: str, slot: int) -> DimensionTypeOut:
    async with books.write() as uow:
        return await DIMENSIONS.create_type(uow, DimensionTypeIn(code=code, name="نوع من", slot=slot))


async def merge(books: Books, loser: UUID, winner: UUID) -> None:
    async with books.write() as uow:
        await DIMENSIONS.merge(uow, loser, winner)


async def refused_merge(books: Books, loser: UUID, winner: UUID) -> ProblemError:
    async with books.write() as uow:
        refused = await refusal(uow, DIMENSIONS.merge(uow, loser, winner))
    assert refused is not None
    return refused


def row_of(books: Books, value_id: UUID) -> dict[str, Any]:
    return books.rows("SELECT * FROM ledger.dimension_value WHERE id = %s", value_id)[0]


def rent_at(books: Books, value_id: UUID, amount: int = 100, **kwargs: Any) -> UUID:
    rent = books.account(RENT)
    lines = [(rent, amount, 0), (books.account(SALES), 0, amount)]
    return books.post(NOWRUZ_1405, lines, dimensions={rent: {"dim2": value_id}}, **kwargs)


# ---------------------------------------------------------------- قاعدهٔ حساب و جایگاه


@pytest.mark.inv("INV-LED-14")
async def test_inv_led_14_a_required_type_owns_its_slot(books: Books) -> None:
    await own_type(books, "contract", 2)  # هم‌جایگاه مرکز هزینه
    rent = books.account(RENT)
    async with books.write() as uow:
        for rules in (
            {"cost_center": "required", "contract": "optional"},
            {"cost_center": "required", "contract": "required"},
        ):
            refused = await refusal(uow, ACCOUNTS.set_dimension_rules(uow, rent, rules))  # type: ignore[arg-type]
            assert refused is not None
            assert [e.pointer for e in fields(refused)] == ["/rules/contract", "/rules/cost_center"]
        # کنار نوع اجباری، نوع ممنوع آزاد است؛ دو نوع اختیاری هم با هم می‌آیند
        await ACCOUNTS.set_dimension_rules(uow, rent, {"cost_center": "optional", "contract": "optional"})
        await ACCOUNTS.set_dimension_rules(uow, rent, {"cost_center": "required", "contract": "forbidden"})
        refused = await refusal(uow, ACCOUNTS.set_dimension_rules(uow, books.account("72"), {"project": "optional"}))
        assert refused is not None  # گروه سند نمی‌گیرد
        assert refused.code is ErrorCode.LEDGER_ACCOUNT_DIMENSION_RULE_INVALID
        refused = await refusal(uow, ACCOUNTS.set_dimension_rules(uow, rent, {"shift": "optional"}))
        assert refused is not None
        assert [(e.pointer, e.code) for e in fields(refused)] == [("/rules/shift", ErrorCode.REFERENCE_NOT_FOUND)]


@pytest.mark.inv("INV-LED-14")
async def test_inv_led_14_the_rule_binds_the_next_journal_only(books: Books) -> None:
    """سند گذشتهٔ بی مرکز هزینه می‌ماند؛ سند تازه بی آن رد و با آن پذیرفته می‌شود."""
    rent, sales = books.account(RENT), books.account(SALES)
    lines = [(rent, 100, 0), (sales, 0, 100)]
    books.post(NOWRUZ_1405, lines)
    async with books.write() as uow:
        await ACCOUNTS.set_dimension_rules(uow, rent, {"cost_center": "required"})
    with pytest.raises(psycopg.errors.RaiseException, match="HK_LEDGER_DIM_REQUIRED"):
        books.post(NOWRUZ_1405, lines)
    rent_at(books, (await center(books, "A1")).id)
    assert books.balance(rent) == 200
    [audit] = books.audits("ledger.account.dimension_rules_set", rent)
    assert audit["details"]["changes"]["dimension_rules"] == [{"cost_center": "optional"}, {"cost_center": "required"}]


@pytest.mark.inv("INV-LED-14")
async def test_inv_led_14_two_people_set_the_rules_of_one_account(books: Books) -> None:
    await own_type(books, "contract", 2)
    rent = books.account(RENT)
    version = books.account_row(rent)["row_version"]

    async def one(index: int) -> None:
        async with books.write() as uow:
            code = ("cost_center", "contract")[index]
            await ACCOUNTS.set_dimension_rules(uow, rent, {code: "required"}, row_version=version)

    results = await race(2, one)
    assert [e.code for e in failures(results) if isinstance(e, ProblemError)] == [ErrorCode.CONCURRENCY_STALE]
    rules = books.rows("SELECT requirement FROM ledger.account_dimension_rule WHERE account_id = %s", rent)
    assert [row["requirement"] for row in rules] == ["required"]


@pytest.mark.inv("INV-LED-15")
async def test_inv_led_15_a_value_lives_in_the_slot_of_its_type(books: Books) -> None:
    kind = await own_type(books, "contract", 3)
    value = await center(books, "K-1", "contract")
    assert (kind.slot, row_of(books, value.id)["slot"]) == (3, 3)
    with (
        pytest.raises(psycopg.errors.Error, match=r"HK_LEDGER_DIM|foreign key"),
        books.session() as conn,
    ):  # جایگاه نوعی که مقدار دارد با هیچ راهی عوض نمی‌شود
        conn.execute("UPDATE ledger.dimension_type SET slot = 2 WHERE id = %s", (kind.id,))
    assert "slot" not in DimensionTypePatch.model_fields
    rent = books.account(RENT)
    async with books.write() as uow:  # حساب خود نوع را می‌پذیرد، پس فقط جایگاه نادرست است
        await ACCOUNTS.set_dimension_rules(uow, rent, {"contract": "optional"})
    with pytest.raises(psycopg.errors.RaiseException, match="HK_LEDGER_DIM_SLOT"):
        rent_at(books, value.id)
    assert books.balance(rent) == 0
    lines = [(rent, 100, 0), (books.account(SALES), 0, 100)]
    books.post(NOWRUZ_1405, lines, dimensions={rent: {"dim3": value.id}})


async def test_a_type_code_exists_once(books: Books) -> None:
    results = await race(3, lambda _: own_type(books, "contract", 3))
    assert {e.code for e in failures(results) if isinstance(e, ProblemError)} == {
        ErrorCode.LEDGER_DIMENSION_DUPLICATE_CODE
    }
    assert len(failures(results)) == 2


async def test_a_required_type_stays_active(books: Books) -> None:
    kind = await own_type(books, "contract", 3)
    async with books.write() as uow:
        await ACCOUNTS.set_dimension_rules(uow, books.account(RENT), {"contract": "required"})
        refused = await refusal(
            uow, DIMENSIONS.update_type(uow, kind.id, DimensionTypePatch(is_active=False), kind.row_version)
        )
        assert refused is not None
        assert (refused.code, refused.params) == (ErrorCode.LEDGER_DIMENSION_TYPE_REQUIRED, {"accounts": 1})
        await ACCOUNTS.set_dimension_rules(uow, books.account(RENT), {})
        off = await DIMENSIONS.update_type(uow, kind.id, DimensionTypePatch(is_active=False), kind.row_version)
        assert not off.is_active
        system = await DIMENSIONS.get_type(uow, books.dimension_type("bank_account"))
        refused = await refusal(
            uow, DIMENSIONS.update_type(uow, system.id, DimensionTypePatch(is_active=False), system.row_version)
        )
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_DIMENSION_MANAGED_ELSEWHERE


# ---------------------------------------------------------------- مقدارها


async def test_values_form_a_tree_without_a_loop(books: Books) -> None:
    top = await center(books, "P", "project", is_group=True)
    middle = await center(books, "P1", "project", is_group=True, parent_id=top.id)
    leaf = await center(books, "P11", "project", parent_id=middle.id)
    async with books.write() as uow:
        for value, parent in ((top, middle.id), (top, top.id), (leaf, uuid4()), (middle, leaf.id)):
            refused = await refusal(
                uow, DIMENSIONS.update_value(uow, value.id, DimensionValuePatch(parent_id=parent), value.row_version)
            )
            assert refused is not None
            assert [e.pointer for e in fields(refused)] == ["/parent_id"]
        moved = await DIMENSIONS.update_value(uow, leaf.id, DimensionValuePatch(parent_id=None), leaf.row_version)
        assert moved.parent_id is None


async def test_two_moves_never_close_a_loop(books: Books) -> None:
    a = await center(books, "PA", "project", is_group=True)
    b = await center(books, "PB", "project", is_group=True)

    async def one(index: int) -> DimensionValueOut:
        child, parent = ((a, b), (b, a))[index]
        async with books.write() as uow:
            patch = DimensionValuePatch(parent_id=parent.id)
            return await DIMENSIONS.update_value(uow, child.id, patch, child.row_version)

    assert len(failures(await race(2, one))) == 1
    assert {row_of(books, a.id)["parent_id"], row_of(books, b.id)["parent_id"]} & {None}


async def test_a_value_of_one_company_is_not_offered_to_another(books: Books) -> None:
    second = Books(books.db, books.tenant, add_company(books.db, books.tenant))
    theirs = await center(books, "S-1", company_id=second.company_id)
    with pytest.raises(psycopg.errors.Error):
        rent_at(books, theirs.id)
    shared = await center(books, "S-2")
    assert (await refused_merge(books, shared.id, theirs.id)).code is ErrorCode.VALIDATION_FAILED


async def test_the_value_of_a_mapping_stays_active(books: Books) -> None:
    value = await center(books, "D-1")
    async with books.write() as uow:
        await MAPPING.create_rule(
            uow, books.company_id,
            PostingRuleIn(posting_key="purchase.expense", account_id=books.account("7206"),
                          conditions={"attr:kind": "rent"}, dimension_defaults={"cost_center": value.id}),
        )  # fmt: skip
        refused = await refusal(
            uow, DIMENSIONS.update_value(uow, value.id, DimensionValuePatch(is_active=False), value.row_version)
        )
        assert refused is not None
        assert (refused.code, refused.params) == (ErrorCode.LEDGER_DIMENSION_MAPPED, {"keys": ["purchase.expense"]})


# ---------------------------------------------------------------- ادغام


@pytest.mark.inv("INV-LED-39")
async def test_inv_led_39_a_into_b_after_b_into_c(books: Books) -> None:
    """A→B پس از B→C یعنی A→C؛ و C→D پس از آن هر سه را به D می‌برد. سند و مانده دست نمی‌خورد."""
    a, b, c, d = [await center(books, code) for code in ("A", "B", "C", "D")]
    for amount, value in ((1, a), (10, b), (100, c), (1000, d)):
        rent_at(books, value.id, amount)
    await merge(books, b.id, c.id)
    await merge(books, a.id, b.id)
    assert row_of(books, a.id)["merged_into_id"] == c.id
    await merge(books, c.id, d.id)
    for value in (a, b, c):
        assert (row_of(books, value.id)["merged_into_id"], row_of(books, value.id)["is_active"]) == (d.id, False)
    totals = books.rows(
        "SELECT v.effective_id, sum(l.debit_base) AS total FROM ledger.journal_line l"
        " JOIN ledger.v_dimension_effective v ON v.dim_value_id = l.dim2_id WHERE l.tenant_id = %s GROUP BY 1",
        books.tenant.id,
    )
    assert [(row["effective_id"], row["total"]) for row in totals] == [(d.id, 1111)]
    events = [event["payload"] for event in books.events("ledger.dimension_value.merged")]
    assert events == [
        {"loser_id": str(b.id), "winner_id": str(c.id)},
        {"loser_id": str(a.id), "winner_id": str(c.id)},
        {"loser_id": str(c.id), "winner_id": str(d.id)},
    ]


@pytest.mark.inv("INV-LED-39")
async def test_inv_led_39_merges_that_make_no_sense(books: Books) -> None:
    a, b = await center(books, "A"), await center(books, "B")
    group = await center(books, "G", is_group=True)
    project = await center(books, "X", "project")
    assert fields(await refused_merge(books, a.id, a.id))[0].code == ErrorCode.LEDGER_DIMENSION_INVALID
    assert fields(await refused_merge(books, a.id, group.id))[0].code == ErrorCode.LEDGER_DIMENSION_INVALID
    assert fields(await refused_merge(books, a.id, project.id))[0].code == ErrorCode.LEDGER_DIMENSION_INVALID
    assert fields(await refused_merge(books, a.id, uuid4()))[0].code == ErrorCode.REFERENCE_NOT_FOUND
    await merge(books, a.id, b.id)
    await merge(books, a.id, b.id)  # تحویل دوبارهٔ همان رویداد
    assert len(books.events("ledger.dimension_value.merged")) == 1
    assert fields(await refused_merge(books, b.id, a.id))[0].code == ErrorCode.LEDGER_DIMENSION_MERGE_CHAIN
    async with books.write() as uow:  # ادغام برگشت ندارد
        version = row_of(books, a.id)["row_version"]
        refused = await refusal(uow, DIMENSIONS.update_value(uow, a.id, DimensionValuePatch(is_active=True), version))
        assert refused is not None


@pytest.mark.inv("INV-LED-39")
async def test_inv_led_39_merges_in_a_chain_at_the_same_time(books: Books) -> None:
    """A→B، B→C و C→A با هم: هیچ ترتیبی حلقه یا زنجیرهٔ دوگامی نمی‌سازد."""
    for round_no in range(3):
        values = [await center(books, f"R{round_no}{code}") for code in "ABC"]

        async def one(i: int, among: list[DimensionValueOut] = values) -> None:
            await merge(books, among[i].id, among[(i + 1) % 3].id)

        results = await race(3, one)
        assert all(isinstance(e, ProblemError) for e in failures(results)), results
        stored = {v.id: row_of(books, v.id) for v in values}
        alive = [i for i, row in stored.items() if row["merged_into_id"] is None]
        assert len(alive) >= 1
        assert all(row["merged_into_id"] in {None, *alive} for row in stored.values())


@pytest.mark.inv("INV-LED-39")
async def test_inv_led_39_a_running_posting_on_the_loser(
    books: Books, running: psycopg.Connection[dict[str, Any]]
) -> None:
    """سندی که پیش از ادغام روی بازنده آغاز شده پس از آن commit می‌شود: گزارش همان سطر را زیر برنده می‌بیند."""
    a, b = await center(books, "A"), await center(books, "B")
    rent_at(books, a.id, conn=running)
    await merge(books, a.id, b.id)
    running.commit()
    [seen] = books.rows(
        "SELECT v.effective_id FROM ledger.journal_line l"
        " JOIN ledger.v_dimension_effective v ON v.dim_value_id = l.dim2_id WHERE l.tenant_id = %s",
        books.tenant.id,
    )
    assert seen["effective_id"] == b.id
    with pytest.raises(psycopg.errors.RaiseException, match="HK_LEDGER_DIM_NOT_POSTABLE"):
        rent_at(books, a.id)


async def test_a_merged_default_posts_to_the_winner(books: Books) -> None:
    a, b = await center(books, "A"), await center(books, "B")
    async with books.write() as uow:
        rule = PostingRuleIn(
            posting_key="purchase.expense", account_id=books.account("7206"), conditions={"attr:kind": "rent"},
            dimension_defaults={"cost_center": a.id},
        )  # fmt: skip
        await MAPPING.create_rule(uow, books.company_id, rule)
    await merge(books, a.id, b.id)
    async with books.read() as uow:
        found = await MAPPING.resolve(uow, books.company_id, "purchase.expense", NOWRUZ_1405, {"attr:kind": "rent"})
    assert found.dimension_defaults == {"cost_center": b.id}


async def test_a_rule_only_for_the_loser_stops_the_merge(books: Books) -> None:
    """قاعدهٔ «مرکز A به حساب اجاره» پس از ادغام A در B به هیچ سندی نمی‌خورد و سندهای B بی‌صدا به حساب پیش‌فرض می‌رفتند."""
    a, b, c = [await center(books, code) for code in ("A", "B", "C")]
    rules: list[tuple[dict[str, str | list[str]], str]] = [
        ({"dim:cost_center": str(a.id)}, "rent"), ({"dim:cost_center": [str(c.id), str(a.id)]}, "power"),
    ]  # fmt: skip
    for conditions, kind in rules:
        async with books.write() as uow:
            rule = PostingRuleIn(
                posting_key="purchase.expense", account_id=books.account("7206"),
                conditions={**conditions, "attr:kind": kind},
            )  # fmt: skip
            made = await MAPPING.create_rule(uow, books.company_id, rule)
        async with books.write() as uow:
            refused = await refusal(uow, DIMENSIONS.merge_own(uow, a.id, b.id))
            assert refused is not None
            assert (refused.code, refused.params) == (
                ErrorCode.LEDGER_DIMENSION_MAPPED, {"keys": ["purchase.expense"]},
            )  # fmt: skip
        async with books.write() as uow:
            await MAPPING.delete_rule(uow, made.id, made.row_version)
    async with books.write() as uow:
        await DIMENSIONS.merge_own(uow, a.id, b.id)
        await DIMENSIONS.merge_own(uow, a.id, b.id)  # تکرار بی‌اثر است
    [audit] = books.audits("ledger.dimension_value.merged")
    assert "rule_keys" not in audit["details"]


async def test_a_merge_of_its_owner_names_the_rules_left_behind(books: Books) -> None:
    """ادغام دو شخص در ماژول صاحبشان رد نمی‌شود؛ ممیزی می‌گوید قاعدهٔ کدام کلیدها مانده است."""
    a, b = await center(books, "A"), await center(books, "B")
    async with books.write() as uow:
        rule = PostingRuleIn(
            posting_key="purchase.expense", account_id=books.account("7206"), conditions={"dim:cost_center": str(a.id)}
        )
        await MAPPING.create_rule(uow, books.company_id, rule)
    await merge(books, a.id, b.id)
    [audit] = books.audits("ledger.dimension_value.merged")
    assert audit["details"] == {"winner_id": str(b.id), "rule_keys": ["purchase.expense"]}


# ---------------------------------------------------------------- مقدار ماژول‌های دیگر


async def test_a_document_makes_the_value_of_its_party_once(books: Books) -> None:
    """دو سند هم‌زمان یک مشتری تازه: یک مقدار، و هر دو همان را می‌گیرند."""
    party = books.party("P-100")

    async def one(_index: int) -> UUID:
        async with books.write() as uow:
            return await DIMENSIONS.ensure_value(
                uow, type_code="party", source_module="parties", entity_id=party, code="P-100", name="مشتری"
            )

    results = await race(5, one)
    assert not failures(results)
    assert len(set(results)) == 1
    async with books.write() as uow:
        value = await DIMENSIONS.get_value(uow, results[0])  # type: ignore[arg-type]
        for call in (
            DIMENSIONS.update_value(uow, value.id, DimensionValuePatch(name="x"), value.row_version),
            DIMENSIONS.merge_own(uow, value.id, value.id),
            DIMENSIONS.create_value(
                uow, DimensionValueCreate(type_id=books.dimension_type("party"), code="P-101", name="x")
            ),
        ):
            refused = await refusal(uow, call)
            assert refused is not None
            assert (refused.code, refused.params) == (
                ErrorCode.LEDGER_DIMENSION_MANAGED_ELSEWHERE, {"module": "parties"},
            )  # fmt: skip


# ---------------------------------------------------------------- درخت زنده، و دو نفر هم‌زمان


async def patched(books: Books, value_id: UUID, **values: Any) -> DimensionValueOut:
    async with books.write() as uow:
        now = await DIMENSIONS.get_value(uow, value_id)
        return await DIMENSIONS.update_value(uow, value_id, DimensionValuePatch(**values), now.row_version)


def assert_live_tree(books: Books) -> None:
    """هیچ مقدار فعالی زیر والد خاموش یا ادغام‌شده نیست؛ چنین مقداری در فهرست فرم سند دیده نمی‌شد."""
    lost = "SELECT c.code FROM ledger.dimension_value c JOIN ledger.dimension_value p ON p.id = c.parent_id"
    assert books.rows(f"{lost} WHERE c.tenant_id = %s AND c.is_active AND NOT p.is_active", books.tenant.id) == []


async def test_a_group_with_active_values_stays_active(books: Books) -> None:
    group = await center(books, "G", is_group=True)
    leaf = await center(books, "L", parent_id=group.id)
    with pytest.raises(ProblemError) as caught:
        await patched(books, group.id, is_active=False)
    assert (caught.value.code, caught.value.params) == (ErrorCode.LEDGER_DIMENSION_HAS_CHILDREN, {"children": 1})
    await patched(books, leaf.id, is_active=False)
    await patched(books, group.id, is_active=False)
    with pytest.raises(ProblemError) as caught:  # برگشتن زیر گروه خاموش، همان حالت است از راه دیگر
        await patched(books, leaf.id, is_active=True)
    assert [e.pointer for e in fields(caught.value)] == ["/is_active"]
    await patched(books, group.id, is_active=True)
    await patched(books, leaf.id, is_active=True)
    assert_live_tree(books)


@pytest.mark.parametrize("other", ["create", "move"])
@pytest.mark.parametrize("closing", ["merge", "deactivate"])
async def test_a_value_never_lands_below_a_closing_group(books: Books, other: str, closing: str) -> None:
    """یکی مقداری را زیر گروه می‌برد و دیگری همان لحظه گروه را ادغام یا خاموش می‌کند."""
    for turn in range(4):
        group = await center(books, f"G{turn}", is_group=True)
        winner = await center(books, f"W{turn}", is_group=True)
        leaf = await center(books, f"L{turn}")

        async def one(
            index: int, turn: int = turn, group: UUID = group.id, winner: UUID = winner.id, leaf: UUID = leaf.id
        ) -> None:
            if index == 0 and other == "create":
                await center(books, f"N{turn}", parent_id=group)
            elif index == 0:
                await patched(books, leaf, parent_id=group)
            elif closing == "merge":
                await merge(books, group, winner)
            else:
                await patched(books, group, is_active=False)

        results = await race(2, one)
        assert all(isinstance(error, ProblemError) for error in failures(results)), results
        assert_live_tree(books)


async def test_a_chain_of_any_depth_has_no_loop(books: Books) -> None:
    """حلقه پس از سی‌ودو سطح هم حلقه است."""
    top = await center(books, "D0", is_group=True)
    below = top.id
    async with books.write() as uow:
        for depth in range(1, 40):
            command = DimensionValueCreate(
                type_id=books.dimension_type("cost_center"),
                code=f"D{depth}",
                name="سطح",
                parent_id=below,
                is_group=True,
            )
            below = await DIMENSIONS.create_value(uow, command)
    with pytest.raises(ProblemError) as caught:
        await patched(books, top.id, parent_id=below)
    assert [e.pointer for e in fields(caught.value)] == ["/parent_id"]


@pytest.mark.inv("INV-LED-14")
async def test_inv_led_14_a_type_is_required_or_switched_off(books: Books) -> None:
    """حسابی که نوع خاموش را اجباری کند دیگر هیچ سندی نمی‌گیرد؛ دو نفر هم‌زمان به آن نمی‌رسند."""
    kind = await own_type(books, "contract", 3)
    rent = books.account(RENT)
    for _ in range(4):

        async def one(index: int) -> None:
            async with books.write() as uow:
                if index == 0:
                    await ACCOUNTS.set_dimension_rules(uow, rent, {"contract": "required"})
                    return
                now = await DIMENSIONS.get_type(uow, kind.id)
                await DIMENSIONS.update_type(uow, kind.id, DimensionTypePatch(is_active=False), now.row_version)

        results = await race(2, one)
        assert len(failures(results)) == 1, results
        dead = books.rows(
            "SELECT 1 FROM ledger.account_dimension_rule r JOIN ledger.dimension_type t ON t.id = r.dimension_type_id"
            " WHERE r.account_id = %s AND NOT t.is_active", rent,
        )  # fmt: skip
        assert dead == []
        async with books.write() as uow:  # از نو
            await ACCOUNTS.set_dimension_rules(uow, rent, {})
            now = await DIMENSIONS.get_type(uow, kind.id)
            await DIMENSIONS.update_type(uow, kind.id, DimensionTypePatch(is_active=True), now.row_version)
