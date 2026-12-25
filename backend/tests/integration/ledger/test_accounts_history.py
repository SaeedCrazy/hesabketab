"""حساب سنددار تاریخ خود را نگه می‌دارد، و دو نفر که هم‌زمان درخت را عوض می‌کنند آن را نمی‌شکنند (INV-LED-16)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
import pytest
from tests.support.concurrency import failures, race
from tests.support.ledger import NOWRUZ_1405, RENT, SALES, Books, behind, fields, refusal

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.accounts import AccountCreate, AccountOut, AccountService, AccountUpdate
from hesabketab.ledger.api.company import CoaLevel, CoaLevelsIn, CompanyConfigService
from hesabketab.ledger.api.mapping import MappingService, PostingRulePatch

pytestmark = pytest.mark.db
ACCOUNTS = AccountService()
CONFIG = CompanyConfigService()
MAPPING = MappingService()


async def made(books: Books, code: str, *, parent: str = "72", **values: Any) -> AccountOut:
    async with books.write() as uow:
        return await ACCOUNTS.create(
            uow,
            AccountCreate(
                company_id=books.company_id, parent_id=books.account(parent), code=code, name="پذیرایی", **values
            ),
        )


async def changed(books: Books, account_id: UUID, version: int, **values: Any) -> AccountOut:
    async with books.write() as uow:
        return await ACCOUNTS.update(uow, account_id, AccountUpdate(**values), version)


async def code_of(books: Books, account_id: UUID, **values: Any) -> ErrorCode | None:
    row = books.account_row(account_id)
    async with books.write() as uow:
        refused = await refusal(uow, ACCOUNTS.update(uow, account_id, AccountUpdate(**values), row["row_version"]))
    return None if refused is None else refused.code


async def deepen(uow: UnitOfWork, books: Books) -> None:
    """یک سطح چهارم با دو رقم زیر سه سطح قالب."""
    levels = await CONFIG.levels(uow, books.company_id)
    deeper = [*levels.levels, CoaLevel(level_no=4, name_fa="تفصیلی", segment_length=2)]
    await CONFIG.set_levels(
        uow, books.company_id, CoaLevelsIn(code_mode=levels.code_mode, levels=deeper), levels.row_version
    )


def posted(books: Books, account_id: UUID, on: date = NOWRUZ_1405, amount: int = 500) -> UUID:
    return books.post(on, [(account_id, amount, 0), (books.account(SALES), 0, amount)])


# ---------------------------------------------------------------- تاریخچه


@pytest.mark.inv("INV-LED-16")
async def test_inv_led_16_an_account_with_postings_keeps_its_meaning(books: Books) -> None:
    food = await made(books, "7240")
    posted(books, food.id)
    for values in (
        {"kind": "group"}, {"account_type": "asset"}, {"role": "EXPENSE_FOOD"}, {"posting_policy": "system_only"},
        {"posting_policy": "subledger_only", "allowed_source_modules": ["purchase"]},
        {"posting_policy": "subledger_only", "allowed_source_modules": ["treasury"], "subledger_kind": "party"},
    ):  # fmt: skip
        assert await code_of(books, food.id, **values) in {
            ErrorCode.LEDGER_ACCOUNT_LOCKED, ErrorCode.LEDGER_ACCOUNT_INVALID_TREE,
        }, values  # fmt: skip
    # نام، برچسب و توضیح تاریخ را عوض نمی‌کند
    tags = ["site", "food", "pl.opex", "food"]
    renamed = await changed(books, food.id, food.row_version, name="پذیرایی و آبدارخانه", tags=tags)
    assert (renamed.name, renamed.tags) == ("پذیرایی و آبدارخانه", ["food", "pl.opex", "site"])
    assert books.balance(food.id) == Decimal(500)
    [audit] = books.audits("ledger.account.updated", food.id)
    assert audit["details"]["changes"] == {
        "name": ["پذیرایی", "پذیرایی و آبدارخانه"], "tags": [["pl.opex"], ["food", "pl.opex", "site"]],
    }  # fmt: skip
    events = [
        e["payload"] for e in books.events("ledger.account.changed") if e["payload"]["account_id"] == str(food.id)
    ]
    assert [(e["change"], sorted(e["changed_fields"])) for e in events] == [
        ("created", []),
        ("updated", ["name", "tags"]),
    ]


async def test_a_currency_in_use_stays_allowed(books: Books) -> None:
    travel = await made(books, "7241", currency_policy="any")
    books.post(NOWRUZ_1405, [(travel.id, 10, 0), (travel.id, 0, 10)], currency="USD", rate=1_000_000)
    assert await code_of(books, travel.id, currency_policy="base_only") is ErrorCode.LEDGER_ACCOUNT_LOCKED
    assert await code_of(books, travel.id, currency_policy="fixed", fixed_currency="EUR") is (
        ErrorCode.LEDGER_ACCOUNT_LOCKED
    )
    assert await code_of(books, travel.id, currency_policy="fixed", fixed_currency="USD") is None


@pytest.mark.inv("INV-LED-16")
async def test_inv_led_16_moving_an_account_keeps_every_balance(books: Books) -> None:
    """سطح دو با همهٔ زیرمجموعه‌اش جابه‌جا می‌شود: کدها عوض می‌شوند، شناسه و ماندهٔ هیچ حسابی نه."""
    async with books.write() as uow:
        group = await ACCOUNTS.create(
            uow, AccountCreate(company_id=books.company_id, parent_id=books.account("7"), code="75", name="تازه",
                               kind="group"),
        )  # fmt: skip
        leaf = await ACCOUNTS.create(
            uow, AccountCreate(company_id=books.company_id, parent_id=group.id, code="7501", name="برگ",
                               tags=["pl.opex"]),
        )  # fmt: skip
        second = await ACCOUNTS.create(  # سرفصل صورت مالی را از برگ کنارش می‌گیرد
            uow, AccountCreate(company_id=books.company_id, parent_id=group.id, code="7502", name="برگ دوم")
        )
    posted(books, leaf.id)
    async with books.write() as uow:
        moved = await ACCOUNTS.move(uow, group.id, books.account("7"), "79")
    assert moved.code == "79"
    assert [books.account_row(i)["code"] for i in (leaf.id, second.id)] == ["7901", "7902"]
    assert books.balance(leaf.id) == Decimal(500)
    async with books.write() as uow:
        refused = await refusal(uow, ACCOUNTS.move(uow, leaf.id, books.account("73"), None))
        assert refused is not None  # کد پیشنهادی 7301 پر است؛ کاربر کد می‌دهد
        assert refused.code is ErrorCode.LEDGER_ACCOUNT_DUPLICATE_CODE
        moved = await ACCOUNTS.move(uow, leaf.id, books.account("73"), "7340")
    assert (moved.code, moved.parent_id) == ("7340", books.account("73"))
    assert books.balance(leaf.id) == Decimal(500)


@pytest.mark.parametrize(("through", "status"), [(date(2026, 4, 20), "open"), (None, "closing"), (None, "locked")])
async def test_a_printed_period_keeps_its_codes(books: Books, through: date | None, status: str) -> None:
    """دفتری که قطعی شده یا سالی که بسته است با کد قبلی چاپ شده؛ حساب سنددار در آن جابه‌جا نمی‌شود، حساب بی‌سند می‌شود."""
    used, unused = await made(books, "7242"), await made(books, "7243")
    posted(books, used.id)
    books.finalize(through, status=status)
    async with books.write() as uow:
        refused = await refusal(uow, ACCOUNTS.move(uow, used.id, books.account("73"), None))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_ACCOUNT_LOCKED
        assert (await ACCOUNTS.move(uow, unused.id, books.account("73"), None)).code == "7343"
    assert books.account_row(used.id)["code"] == "7242"


async def test_an_account_moves_only_under_its_own_kind(books: Books) -> None:
    food = await made(books, "7244")
    async with books.write() as uow:
        for parent in ("61", "7", RENT):  # نوع دیگر، سطح دیگر، حساب ثبتی
            refused = await refusal(uow, ACCOUNTS.move(uow, food.id, books.account(parent), None))
            assert refused is not None
            assert fields(refused)[0].pointer == "/new_parent_id"
        refused = await refusal(uow, ACCOUNTS.move(uow, food.id, books.account("73"), "7301"))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_ACCOUNT_DUPLICATE_CODE


async def test_the_account_of_a_mapping_stays_active(books: Books) -> None:
    """خاموش کردن حساب فروش تا وقتی نگاشتی به آن می‌رود رد می‌شود؛ پس از بردن نگاشت پذیرفته است."""
    sales = books.account(SALES)
    async with books.write() as uow:
        refused = await refusal(uow, ACCOUNTS.update(uow, sales, AccountUpdate(is_active=False), 1))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_ACCOUNT_MAPPED
        assert "sales.revenue" in refused.params["keys"]
    service = books.account("6102")
    for rule in books.rows("SELECT * FROM ledger.posting_rule WHERE account_id = %s", sales):
        async with books.write() as uow:
            await MAPPING.update_rule(uow, rule["id"], PostingRulePatch(account_id=service), rule["row_version"])
    assert (await changed(books, sales, 1, is_active=False)).is_active is False
    with pytest.raises(psycopg.errors.RaiseException, match="HK_LEDGER_ACCOUNT"):
        posted(books, books.account(RENT))  # فروش دیگر سند نمی‌گیرد


async def test_only_an_unused_account_is_deleted(books: Books) -> None:
    unused, used = await made(books, "7245"), await made(books, "7246")
    posted(books, used.id)
    async with books.write() as uow:
        for account_id in (used.id, books.account("72"), books.account(SALES)):  # سند، زیرمجموعه، نگاشت
            version = books.account_row(account_id)["row_version"]
            refused = await refusal(uow, ACCOUNTS.delete(uow, account_id, version))
            assert refused is not None
            assert refused.code is ErrorCode.LEDGER_ACCOUNT_IN_USE
        await ACCOUNTS.delete(uow, unused.id, unused.row_version)
    assert not books.rows("SELECT 1 FROM ledger.account WHERE id = %s", unused.id)
    assert len(books.audits("ledger.account.deleted", unused.id)) == 1


async def test_a_code_typed_in_persian_is_the_same_code(books: Books) -> None:
    assert (await made(books, "۷۲۴۷")).code == "7247"
    with pytest.raises(ProblemError) as caught:
        await made(books, "\u0667\u0662\u0664\u0667")  # رقم عربی همان کد است
    assert caught.value.code is ErrorCode.LEDGER_ACCOUNT_DUPLICATE_CODE


async def test_a_wrong_field_is_named(books: Books) -> None:
    parent = books.account("72")
    cases: list[tuple[dict[str, Any], str]] = [
        ({"code": "7248", "account_type": "asset"}, "/account_type"),
        ({"code": "8248"}, "/code"),
        ({"code": "724"}, "/code"),
        ({"code": "7248", "currency_policy": "fixed"}, "/fixed_currency"),
        ({"code": "7248", "currency_policy": "fixed", "fixed_currency": "XXZ"}, "/fixed_currency"),
        ({"code": "7248", "revalue_fx": True}, "/revalue_fx"),
        ({"code": "7248", "posting_policy": "subledger_only"}, "/allowed_source_modules"),
        ({"code": "7248", "parent_id": books.account(RENT)}, "/parent_id"),
        ({"code": "7248", "parent_id": books.tenant.id}, "/parent_id"),
        ({"code": "9", "parent_id": None}, "/account_type"),
    ]
    async with books.write() as uow:
        for values, pointer in cases:
            command = AccountCreate.model_validate(
                {"company_id": books.company_id, "parent_id": parent, "name": "x"} | values
            )
            refused = await refusal(uow, ACCOUNTS.create(uow, command))
            assert refused is not None, values
            assert [e.pointer for e in fields(refused)] == [pointer], values


async def test_the_natural_side_of_a_new_account(books: Books) -> None:
    assert (await made(books, "7249")).nature == "debit"
    assert (await made(books, "6140", parent="61")).nature == "credit"
    assert (await made(books, "6141", parent="61", nature="debit")).nature == "debit"  # حساب کاهنده


async def test_the_assistant_never_touches_the_chart(books: Books) -> None:
    with pytest.raises(ProblemError) as caught:
        async with books.write(actor_via="assistant") as uow:
            await ACCOUNTS.update(uow, books.account(RENT), AccountUpdate(name="x"), 1)
    assert caught.value.code is ErrorCode.ASSISTANT_PRINCIPAL_WRITE_FORBIDDEN


# ---------------------------------------------------------------- هم‌زمانی با اتصال‌های واقعی


@pytest.mark.inv("INV-LED-16")
async def test_inv_led_16_a_running_posting_wins_over_a_change_of_kind(
    books: Books, running: psycopg.Connection[dict[str, Any]]
) -> None:
    """سندی که هنوز commit نشده هم سند است: تبدیل حساب به گروه منتظر می‌ماند و سپس رد می‌شود."""
    food = await made(books, "7250")
    books.post(NOWRUZ_1405, [(food.id, 70, 0), (books.account(SALES), 0, 70)], conn=running)
    with pytest.raises(ProblemError) as caught:
        await behind(books, changed(books, food.id, food.row_version, kind="group"), running.commit)
    assert caught.value.code in {ErrorCode.LEDGER_ACCOUNT_LOCKED, ErrorCode.LEDGER_ACCOUNT_INVALID_TREE}
    assert books.account_row(food.id)["kind"] == "posting"
    assert books.balance(food.id) == Decimal(70)


async def test_a_rolled_back_posting_leaves_the_account_free(
    books: Books, running: psycopg.Connection[dict[str, Any]]
) -> None:
    food = await made(books, "7251")
    books.post(NOWRUZ_1405, [(food.id, 70, 0), (books.account(SALES), 0, 70)], conn=running)
    done = await behind(books, changed(books, food.id, food.row_version, kind="group"), running.rollback)
    assert done.kind == "group"


async def test_two_people_edit_the_same_account(books: Books) -> None:
    food = await made(books, "7252")
    results = await race(5, lambda i: changed(books, food.id, food.row_version, name=f"نام {i}"))
    assert len(failures(results)) == 4
    assert {e.code for e in failures(results) if isinstance(e, ProblemError)} == {ErrorCode.CONCURRENCY_STALE}
    assert books.account_row(food.id)["row_version"] == food.row_version + 1


async def test_two_people_create_the_same_code(books: Books) -> None:
    results = await race(4, lambda _: made(books, "7253"))
    assert {e.code for e in failures(results) if isinstance(e, ProblemError)} == {
        ErrorCode.LEDGER_ACCOUNT_DUPLICATE_CODE
    }
    assert len(failures(results)) == 3


@pytest.mark.inv("INV-LED-16")
async def test_inv_led_16_a_child_and_a_change_of_its_parent(books: Books) -> None:
    """یکی زیر حساب گروه برگ می‌سازد و دیگری هم‌زمان همان گروه را ثبتی می‌کند: هر دو با هم ممکن نیست."""
    async with books.write() as uow:
        await deepen(uow, books)
        group = await ACCOUNTS.create(
            uow, AccountCreate(company_id=books.company_id, parent_id=books.account("72"), code="7260", name="گروه",
                               kind="group"),
        )  # fmt: skip

    async def one(index: int) -> AccountOut:
        if index == 0:
            async with books.write() as uow:
                return await ACCOUNTS.create(
                    uow, AccountCreate(company_id=books.company_id, parent_id=group.id, code="726001", name="برگ",
                                       tags=["pl.opex"]),
                )  # fmt: skip
        return await changed(books, group.id, group.row_version, kind="posting", tags=["pl.opex"])

    results = await race(2, one)
    assert len(failures(results)) == 1
    children = books.rows("SELECT 1 FROM ledger.account WHERE parent_id = %s", group.id)
    assert (books.account_row(group.id)["kind"] == "group") == bool(children)


async def test_moves_of_a_parent_and_its_child_do_not_mix_codes(books: Books) -> None:
    async with books.write() as uow:
        group = await ACCOUNTS.create(
            uow, AccountCreate(company_id=books.company_id, parent_id=books.account("7"), code="77", name="گروه",
                               kind="group"),
        )  # fmt: skip
        leaf = await ACCOUNTS.create(
            uow, AccountCreate(company_id=books.company_id, parent_id=group.id, code="7701", name="برگ",
                               tags=["pl.opex"]),
        )  # fmt: skip

    async def one(index: int) -> AccountOut:
        async with books.write() as uow:
            if index == 0:
                return await ACCOUNTS.move(uow, group.id, books.account("7"), "78")
            return await ACCOUNTS.move(uow, leaf.id, group.id, "7709" if index == 1 else None)

    await race(2, one)
    parent, child = books.account_row(group.id), books.account_row(leaf.id)
    assert child["code"].startswith(parent["code"])
