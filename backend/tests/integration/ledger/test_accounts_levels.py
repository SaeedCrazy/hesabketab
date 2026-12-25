"""سطح‌های کدینگ، سطح دفترهای قانونی و الکترونیکی، و درخت با کد آزاد (۰۳ §۵-۳، §۵-۱۵)."""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

import psycopg
import pytest
from tests.support.http import EdgeUnderTest
from tests.support.ledger import Books, add_company, behind, fields, refusal

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.accounts import AccountCreate, AccountOut, AccountService, AccountUpdate
from hesabketab.ledger.api.company import CoaLevel, CoaLevelsIn, CompanyConfigPatch, CompanyConfigService
from hesabketab.ledger.domain.accounts import AccountKind

pytestmark = pytest.mark.db
ACCOUNTS = AccountService()
CONFIG = CompanyConfigService()


async def configure(books: Books, **values: Any) -> ProblemError | None:
    async with books.write() as uow:
        now = await CONFIG.get(uow, books.company_id)
        patch = CompanyConfigPatch(**values)
        return await refusal(uow, CONFIG.update(uow, books.company_id, patch, now.row_version))


async def set_depth(books: Books, depth: int) -> ProblemError | None:
    """سطح‌های قالب، کوتاه‌تر یا با سطح‌های دو رقمی تازه."""
    async with books.write() as uow:
        now = await CONFIG.levels(uow, books.company_id)
        more = [CoaLevel(level_no=n, name_fa=f"سطح {n}", segment_length=2) for n in range(len(now.levels) + 1, 10)]
        wanted = CoaLevelsIn(code_mode=now.code_mode, levels=[*now.levels, *more][:depth])
        return await refusal(uow, CONFIG.set_levels(uow, books.company_id, wanted, now.row_version))


# ---------------------------------------------------------------- سطح دفترها


async def test_the_electronic_book_keeps_the_level_it_reads(books: Books) -> None:
    """ستون تفصیل دفتر الکترونیکی از سطح چهار است؛ حذف آن سطح، فایل ارسالی را بی‌صدا خالی می‌کرد."""
    assert await set_depth(books, 4) is None
    assert await configure(books, eledger_detail_source="level:4") is None
    refused = await set_depth(books, 3)
    assert [(e.pointer, e.code) for e in fields(refused)] == [("/levels", ErrorCode.VALIDATION_TOO_SHORT)]
    assert await configure(books, eledger_detail_source="none") is None
    assert await set_depth(books, 3) is None
    refused = await configure(books, eledger_detail_source="level:4")
    assert [(e.pointer, e.code) for e in fields(refused)] == [("/eledger_detail_source", ErrorCode.REFERENCE_NOT_FOUND)]


async def test_no_account_posts_above_the_official_books(books: Books) -> None:
    """دفتر روزنامه و کل از جمع حساب‌های معین ساخته می‌شود؛ سند حسابی بالاتر از معین در هیچ‌کدام نمی‌آمد."""
    async with books.write() as uow:
        for parent, code in ((books.account("7"), "79"), (None, "9")):
            command = AccountCreate(
                company_id=books.company_id, parent_id=parent, code=code, name="حساب", tags=["pl.opex"],
                account_type=None if parent else "expense",
            )  # fmt: skip
            refused = await refusal(uow, ACCOUNTS.create(uow, command))
            assert [(e.pointer, e.code) for e in fields(refused)] == [("/kind", ErrorCode.LEDGER_ACCOUNT_INVALID_TREE)]
        group = await ACCOUNTS.create(
            uow, AccountCreate(company_id=books.company_id, parent_id=books.account("7"), code="79", name="گروه",
                               kind="group"),
        )  # fmt: skip
        patch = AccountUpdate(kind="posting", tags=["pl.opex"])
        refused = await refusal(uow, ACCOUNTS.update(uow, group.id, patch, group.row_version))
        assert [e.pointer for e in fields(refused)] == ["/kind"]


async def test_a_book_level_stays_above_its_accounts(books: Books) -> None:
    assert await set_depth(books, 4) is None
    for values in ({"eledger_moein_level": 4}, {"legal_book_level": 4}):
        refused = await configure(books, **values)
        assert [(e.pointer, e.code) for e in fields(refused)] == [
            (f"/{next(iter(values))}", ErrorCode.VALIDATION_RANGE)
        ]
    assert await configure(books, eledger_kol_level=1, eledger_moein_level=2) is None
    assert await configure(books, eledger_moein_level=3, eledger_kol_level=2) is None


@pytest.mark.parametrize(("through", "status"), [(date(2026, 4, 20), "open"), (None, "closing"), (None, "locked")])
async def test_books_that_are_settled_keep_their_levels(books: Books, through: date | None, status: str) -> None:
    books.finalize(through, status=status)
    for values in (
        {"legal_book_level": 1},
        {"eledger_kol_level": 1},
        {"eledger_kol_level": 1, "eledger_moein_level": 2},
    ):
        refused = await configure(books, **values)
        assert refused is not None, values
        assert refused.code is ErrorCode.LEDGER_COMPANY_BOOK_LEVELS_LOCKED
    assert await configure(books, fx_rounding_mode="half_even") is None
    assert await configure(books, eledger_detail_source="dim_slot:2") is None  # تا فایلی فرستاده نشده آزاد است


async def test_a_year_that_is_being_closed_counts(books: Books, running: psycopg.Connection[dict[str, Any]]) -> None:
    """یکی سال را می‌بندد و دیگری همان لحظه سطح دفتر را عوض می‌کند؛ دومی منتظر می‌ماند و رد می‌شود."""
    with books.db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE ledger.fiscal_period SET status = 'closed' WHERE company_id = %s", (books.company_id,))
    running.execute("UPDATE ledger.fiscal_year SET status = 'closing' WHERE company_id = %s", (books.company_id,))
    refused = await behind(books, configure(books, legal_book_level=1), running.commit)
    assert refused is not None
    assert refused.code is ErrorCode.LEDGER_COMPANY_BOOK_LEVELS_LOCKED


async def test_a_file_that_was_made_keeps_its_levels(books: Books) -> None:
    [year] = books.years()
    with books.db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")  # ساخت فایل کار بخش خروجی دفتر الکترونیکی است
        conn.execute(
            "INSERT INTO ledger.eledger_export (tenant_id, company_id, fiscal_year_id, from_date, to_date,"
            " format_rule_key, format_version, row_count, total_debit, total_credit, file_sha256)"
            " VALUES (%s, %s, %s, %s, %s, 'tax.eledger.format', '1404-02', 0, 0, 0, '\\x01')",
            (books.tenant.id, books.company_id, year["id"], year["start_date"], year["end_date"]),
        )
    for values in ({"eledger_detail_source": "dim_slot:2"}, {"legal_book_level": 1}):
        refused = await configure(books, **values)
        assert refused is not None, values
        assert refused.code is ErrorCode.LEDGER_COMPANY_BOOK_LEVELS_LOCKED


# ---------------------------------------------------------------- کد آزاد


async def free_chart(books: Books) -> tuple[Books, dict[str, UUID]]:
    """کدینگ نرم‌افزار قبلی: کد فرزند ربطی به کد والد ندارد و می‌تواند از آن کوچک‌تر باشد."""
    old = Books(books.db, books.tenant, add_company(books.db, books.tenant))
    ids: dict[str, UUID] = {}
    chart: list[tuple[str, str | None, AccountKind]] = [
        ("9", None, "group"), ("1", "9", "group"), ("5", "9", "group"), ("11", "1", "posting"),
        ("111", "1", "posting"), ("0", "5", "posting"),
    ]  # fmt: skip
    async with old.write() as uow:
        await ACCOUNTS.apply_template(uow, old.company_id, "ir.general", 1, keep_legacy=True, modules=[])
        for code, parent, kind in chart:
            command = AccountCreate(
                company_id=old.company_id, parent_id=ids.get(parent or ""), code=code, name=f"حساب {code}", kind=kind,
                account_type=None if parent else "expense", legacy_system="old_soft", legacy_code=code,
            )  # fmt: skip
            ids[code] = (await ACCOUNTS.create(uow, command)).id
    return old, ids


async def test_every_parent_comes_before_its_children(books: Books, edge: EdgeUnderTest) -> None:
    old, _ = await free_chart(books)
    owner = await edge.client(books.tenant.owner)
    for company in (old.company_id, books.company_id):
        answer = await owner.get(f"/api/v1/ledger/companies/{company}/accounts/tree")
        seen: set[str] = set()
        for node in answer.json()["accounts"]:
            assert node["parent_id"] is None or node["parent_id"] in seen, node
            seen.add(node["id"])
        assert len(seen) >= 6


async def test_a_free_code_grows_into_the_codes_below_it(books: Books) -> None:
    """«۱» که «۱۱» می‌شود، زیرحساب «۱۱» را پیش از خودش «۱۱۱» می‌کند و آن یکی را پیش از آن «۱۱۱۱»؛ و برگشتش هم می‌شود."""
    old, ids = await free_chart(books)

    async def move(code: str) -> AccountOut:
        async with old.write() as uow:
            return await ACCOUNTS.move(uow, ids["1"], ids["9"], code)

    def codes() -> list[str]:
        return [old.account_row(ids[name])["code"] for name in ("1", "11", "111", "0")]

    assert (await move("11")).code == "11"
    assert codes() == ["11", "111", "1111", "0"]
    assert (await move("1")).code == "1"
    assert codes() == ["1", "11", "111", "0"]
    with pytest.raises(ProblemError) as caught:
        await move("5")
    assert caught.value.code is ErrorCode.LEDGER_ACCOUNT_DUPLICATE_CODE
    assert codes() == ["1", "11", "111", "0"]
