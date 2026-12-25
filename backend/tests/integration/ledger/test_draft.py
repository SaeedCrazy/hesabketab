"""پیش‌نویس سند دستی: ذخیرهٔ ناقص، ویرایش با نسخه، منشأ، ارسال و رونوشت (INV-LED-45، INV-LED-26)."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError
from tests.support.concurrency import failures, race
from tests.support.fake_module import line, request, value
from tests.support.ledger import NOWRUZ_1405, Books, add_company, fields, refusal
from tests.support.vouchers import (
    AZAR,
    CREATE,
    DRAFTS,
    POST,
    READ,
    SUSPENSE,
    WRITERS,
    add_branch,
    as_update,
    clerk,
    count,
    dimension,
    draft,
    drafted,
    journal,
    lines,
    post,
    side,
    submit,
)

from hesabketab.kernel.context import Principal
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.ledger.api.drafts import DraftCopy, DraftLine
from hesabketab.ledger.api.journals import JournalQuery
from hesabketab.ledger.api.rates import FxRateService

pytestmark = pytest.mark.db
QUERY = JournalQuery()


def _at(refused: ProblemError | None) -> list[tuple[str, str]]:
    return [(error.pointer, error.code) for error in fields(refused)]


# ---------------------------------------------------------------- ذخیره


async def test_an_unfinished_draft_is_saved_and_read_back(books: Books) -> None:
    """پیش‌نویس نامتراز و بی‌حساب ذخیره می‌شود و هیچ چیزی در دفتر نمی‌نشیند."""
    cost_center = {"cost_center": _cost_center(books)}
    entries = (
        side(books.account("7202"), "1500", dimensions=cost_center, quantity="2.5", description="اجارهٔ آذر"),
        side(None),
    )
    saved = await drafted(books, draft(books, *entries))
    async with books.read() as uow:
        shown = await QUERY.get(uow, saved.id)
    assert shown == saved
    assert (shown.kind, shown.status, shown.created_via, shown.reference_no) == ("draft", "editing", "user", None)
    first, second = shown.lines
    assert (first.account_code, first.debit, first.quantity) == ("7202", Decimal(1500), Decimal("2.5"))
    assert [(d.type_code, d.code) for d in first.dimensions] == [("cost_center", "CC1")]
    assert (second.account_id, second.debit, second.credit) == (None, Decimal(0), Decimal(0))
    assert count(books, "journal") == 0
    assert books.audits("ledger.journal_draft.created", saved.id)[0]["details"]["via"] == "user"


def _cost_center(books: Books, code: str = "CC1") -> UUID:
    [row] = books.rows(
        "INSERT INTO ledger.dimension_value (tenant_id, dimension_type_id, code, name) VALUES (%s, %s, %s, 'فروشگاه')"
        " RETURNING id",
        books.tenant.id, books.dimension_type("cost_center"), code,
    )  # fmt: skip
    found: UUID = row["id"]
    return found


def test_a_line_has_one_side_and_no_float() -> None:
    for wrong in ({"debit": "1", "credit": "1"}, {"debit": "-1"}, {"debit": 1.5}, {"exchange_rate": "0"}):
        with pytest.raises(ValidationError):
            DraftLine.model_validate(wrong)


async def test_a_draft_never_points_to_what_does_not_exist(books: Books) -> None:
    """شناسهٔ ناموجود و شناسهٔ شرکت دیگر یک پاسخ دارند و هر کدام با جای خودش."""
    other_company = add_company(books.db, books.tenant)
    foreign = side(
        uuid4(), 1, branch_id=str(uuid4()), currency="XXX", rate_type="nothing",
        dimensions={"cost_center": str(uuid4()), "no_type": str(uuid4())},
    )  # fmt: skip
    async with books.write() as uow:
        refused = await refusal(uow, DRAFTS.create_draft(uow, draft(books, side(None), foreign, branch_id=uuid4())))
    missing = ErrorCode.REFERENCE_NOT_FOUND.value
    assert _at(refused) == [
        ("/branch_id", missing),
        ("/lines/1/branch_id", missing),
        ("/lines/1/account_id", missing),
        ("/lines/1/currency", missing),
        ("/lines/1/rate_type", missing),
        ("/lines/1/dimensions/cost_center", missing),
        ("/lines/1/dimensions/no_type", missing),
    ]
    [value_row] = books.rows(
        "INSERT INTO ledger.dimension_value (tenant_id, dimension_type_id, code, name, company_id)"
        " VALUES (%s, %s, 'OTHER', 'مال شرکت دیگر', %s) RETURNING id",
        books.tenant.id, books.dimension_type("cost_center"), other_company,
    )  # fmt: skip
    entry = side(books.account("7202"), 1, dimensions={"cost_center": value_row["id"]})
    async with books.write() as uow:
        refused = await refusal(uow, DRAFTS.create_draft(uow, draft(books, entry)))
    assert _at(refused) == [("/lines/0/dimensions/cost_center", missing)]


async def test_two_dimensions_of_one_slot_are_refused(books: Books) -> None:
    """هر جایگاه یک تفصیلی: دومی بی‌خبر جای اولی را نمی‌گیرد."""
    twice = {"bank_account": _bank(books), "party": dimension(books, "party")}
    async with books.write() as uow:
        entry = side(books.account("7202"), 1, dimensions=twice)
        refused = await refusal(uow, DRAFTS.create_draft(uow, draft(books, entry)))
    assert _at(refused) == [("/lines/0/dimensions/party", ErrorCode.LEDGER_DIMENSION_INVALID.value)]


async def test_a_party_before_its_module_exists_is_a_field_error(books: Books) -> None:
    """تا فاز ۲ ماژول اشخاص برچسبی نمی‌دهد: ۴۲۲ با جای فیلد، نه ۵۰۰."""
    party = {"party": uuid4()}
    async with books.write() as uow:
        refused = await refusal(
            uow, DRAFTS.create_draft(uow, draft(books, side(books.account("5101"), 1, dimensions=party)))
        )
    assert _at(refused) == [("/lines/0/dimensions/party", ErrorCode.REFERENCE_NOT_FOUND.value)]


# ---------------------------------------------------------------- ویرایش و حذف


async def test_editing_replaces_the_lines_and_needs_the_seen_version(books: Books) -> None:
    saved = await drafted(books)
    editor = clerk(books, READ, CREATE)
    cmd = as_update(draft(books, amount=250), description="شرح تازه", journal_type="adjustment")
    async with books.write(editor) as uow:
        changed = await DRAFTS.update_draft(uow, saved.id, cmd, saved.row_version)
    assert [(entry.debit, entry.credit) for entry in changed.lines] == [
        (Decimal(250), Decimal(0)),
        (Decimal(0), Decimal(250)),
    ]
    assert (changed.description, changed.journal_type, changed.edited_by) == (
        "شرح تازه",
        "adjustment",
        [editor.user_id],
    )
    for call in (
        lambda uow: DRAFTS.update_draft(uow, saved.id, cmd, saved.row_version),
        lambda uow: DRAFTS.discard_draft(uow, saved.id, saved.row_version),
        lambda uow: DRAFTS.submit(uow, saved.id, saved.row_version),
    ):
        async with books.write() as uow:
            refused = await refusal(uow, call(uow))
        assert refused is not None
        assert refused.code is ErrorCode.CONCURRENCY_STALE


async def test_an_edit_is_audited_with_its_editor(books: Books) -> None:
    """ممیزی ویرایش می‌گوید چه کسی، کدام پیش‌نویس و با چه نتیجه‌ای؛ ویرایش ردشده ردی نمی‌گذارد."""
    saved = await drafted(books)
    assert books.audits("ledger.journal_draft.updated", saved.id) == []
    editor = clerk(books, READ, CREATE)
    cmd = as_update(
        draft(books, *(side(books.account("7205"), 5), side(books.account(SUSPENSE), 0, 5), side(None))),
        description="شرح تازه", journal_type="adjustment", journal_date=AZAR - timedelta(days=1),
    )  # fmt: skip
    async with books.write(editor) as uow:
        await DRAFTS.update_draft(uow, saved.id, cmd, saved.row_version)
    async with books.write() as uow:
        assert await refusal(uow, DRAFTS.update_draft(uow, saved.id, cmd, saved.row_version)) is not None
    [entry] = books.audits("ledger.journal_draft.updated", saved.id)
    assert (entry["actor_user_id"], entry["company_id"], entry["outcome"]) == (
        editor.user_id, books.company_id, "success",
    )  # fmt: skip
    assert entry["details"] == {
        "date": (AZAR - timedelta(days=1)).isoformat(),
        "type": "adjustment",
        "lines": 3,
        "description": "شرح تازه",
    }


async def test_two_editors_at_once_lose_nothing_silently(books: Books) -> None:
    saved = await drafted(books)

    async def edit(index: int) -> object:
        async with books.write() as uow:
            cmd = as_update(draft(books, amount=1000 + index))
            return await DRAFTS.update_draft(uow, saved.id, cmd, saved.row_version)

    [lost, *others] = failures(await race(4, edit))
    assert len(others) == 2
    assert {error.code for error in (lost, *others) if isinstance(error, ProblemError)} == {ErrorCode.CONCURRENCY_STALE}
    assert len(books.rows("SELECT id FROM ledger.journal_draft_line WHERE draft_id = %s", saved.id)) == 2


async def test_a_discarded_draft_is_gone_and_audited(books: Books) -> None:
    saved = await drafted(books)
    async with books.write() as uow:
        await DRAFTS.discard_draft(uow, saved.id, saved.row_version)
    assert (count(books, "journal_draft"), count(books, "journal_draft_line")) == (0, 0)
    assert len(books.audits("ledger.journal_draft.discarded", saved.id)) == 1
    async with books.write() as uow:
        refused = await refusal(uow, DRAFTS.submit(uow, saved.id, saved.row_version))
    assert refused is not None
    assert refused.code is ErrorCode.LEDGER_JOURNAL_NOT_FOUND


@pytest.mark.inv("INV-LED-45")
async def test_inv_led_45_the_origin_comes_from_the_actor(books: Books) -> None:
    """بدنه منشأ نمی‌پذیرد: کاربر، کلید API و دستیار هرکدام نشان خودشان را می‌گذارند."""
    with pytest.raises(ValidationError):
        draft(books, created_via="recurring")
    key = Principal(kind="user", user_id=books.tenant.owner.user_id, api_key_id=uuid7())
    by_key = await drafted(books, principal=key)
    by_assistant = await drafted(books, actor_via="assistant")
    async with books.write(actor_via="assistant") as uow:
        assistant_copy = await DRAFTS.copy_to_draft(uow, by_key.id)
    async with books.write() as uow:
        own_copy = await DRAFTS.copy_to_draft(uow, by_key.id)
    origins = [saved.created_via for saved in (by_key, by_assistant, assistant_copy, own_copy)]
    assert origins == ["api", "assistant", "assistant", "copy"]


# ---------------------------------------------------------------- ارسال


async def test_submitting_moves_the_draft_into_the_ledger(books: Books) -> None:
    """سند همان شناسهٔ پیش‌نویس را دارد، پیش‌نویس می‌رود، و سند منبعی بیرون از دفتر ندارد."""
    saved = await drafted(books)
    done = await submit(books, saved)
    assert done.outcome == "posted"
    assert done.posting is not None
    assert (done.posting.journal_id, done.posting.reference_no) == (saved.id, 1)
    row = journal(books, saved.id)
    assert (row["journal_type"], row["source_module"], row["source_doc_id"], row["status"]) == (
        "manual", "ledger", None, "temporary",
    )  # fmt: skip
    assert count(books, "journal_draft") == 0
    async with books.read() as uow:
        shown = await QUERY.get(uow, saved.id)
    assert (shown.kind, shown.status, len(shown.lines)) == ("journal", "temporary", 2)
    [event] = books.events("ledger.journal.posted")
    assert event["aggregate_id"] == saved.id
    [audit] = books.audits("ledger.journal_draft.submitted", saved.id)
    assert audit["details"]["created_by"] == str(books.tenant.owner.user_id)


async def test_everything_missing_is_named_in_the_shape_of_the_draft(books: Books) -> None:
    """موتور ثبت سطر را جور دیگری می‌بیند؛ کاربر جای ایراد را در همان بدنهٔ خودش می‌گیرد."""
    unfinished = await drafted(books, draft(books, side(None, 5)))
    async with books.write() as uow:
        refused = await refusal(uow, DRAFTS.submit(uow, unfinished.id, unfinished.row_version))
    missing = ErrorCode.VALIDATION_MISSING.value
    assert _at(refused) == [("/lines", missing), ("/lines/0/account_id", missing)]

    wrong = draft(books, side(books.account("1201"), 5), side(books.account("7205"), 0, "0.5"))
    saved = await drafted(books, wrong)
    async with books.write() as uow:
        refused = await refusal(uow, DRAFTS.submit(uow, saved.id, saved.row_version))
    expected = [
        ("/lines/0/account_id", ErrorCode.LEDGER_ACCOUNT_CONTROL_ONLY.value),
        ("/lines/0/dimensions", ErrorCode.LEDGER_DIMENSION_INVALID.value),
        ("/lines/1/credit", ErrorCode.LEDGER_JOURNAL_LINE_AMOUNT_INVALID.value),
    ]
    assert sorted(_at(refused)) == expected
    async with books.read() as uow:
        assert sorted((item.pointer, item.code) for item in await DRAFTS.validate(uow, wrong)) == expected
    assert count(books, "journal") == 0
    [kept] = books.rows("SELECT status FROM ledger.journal_draft WHERE id = %s", saved.id)
    assert kept["status"] == "editing"


async def test_validation_writes_nothing_and_agrees_with_posting(books: Books) -> None:
    """سنجش در تراکنش فقط‌خواندنی: سند درست ایرادی ندارد و سند نامتراز همان ایراد ثبت را می‌گیرد."""
    async with books.read() as uow:
        assert await DRAFTS.validate(uow, draft(books)) == []
        uneven = draft(books, side(books.account(SUSPENSE), 10), side(books.account("7205"), 0, 9))
        [problem] = await DRAFTS.validate(uow, uneven)
        assert (problem.pointer, problem.code) == ("/lines", ErrorCode.LEDGER_JOURNAL_UNBALANCED.value)
        assert problem.params == {"debit": "10", "credit": "9"}
        late = draft(books, journal_date=NOWRUZ_1405 - timedelta(days=1))
        [problem] = await DRAFTS.validate(uow, late)
        assert problem.pointer == "/journal_date"


async def test_two_people_submitting_one_draft_post_it_once(books: Books) -> None:
    """یکی ثبت می‌کند و بقیه می‌فهمند که با چه شماره‌ای ثبت شده است."""
    saved = await drafted(books)
    results = await race(5, lambda _: submit(books, saved))
    refused = failures(results)
    assert len(refused) == 4
    assert all(isinstance(error, ProblemError) for error in refused)
    assert {error.code for error in refused if isinstance(error, ProblemError)} == {
        ErrorCode.LEDGER_JOURNAL_ALREADY_POSTED
    }
    assert count(books, "journal") == 1


async def test_a_foreign_currency_line_takes_the_rate_of_the_day(books: Books) -> None:
    async with books.write() as uow:
        await FxRateService().set_rate(uow, "official", "USD", AZAR, Decimal(600_000))
    bank = _bank(books)
    entries = (
        side(books.account("1102"), "10.5", currency="USD", dimensions={"bank_account": bank}),
        side(books.account("7205"), 0, 6_300_000),
    )
    saved = await drafted(books, draft(books, *entries))
    assert saved.lines[0].exchange_rate is None
    done = await submit(books, saved)
    assert done.posting is not None
    [first, second] = lines(books, saved.id)
    assert (first["currency"], first["exchange_rate"], first["debit_base"]) == ("USD", 600_000, 6_300_000)
    assert second["credit_base"] == 6_300_000


def _bank(books: Books) -> UUID:
    [row] = books.rows(
        "INSERT INTO ledger.dimension_value (tenant_id, dimension_type_id, code, name, source_module, source_entity_id)"
        " VALUES (%s, %s, 'BANK1', 'بانک ارزی', 'treasury', uuidv7()) RETURNING id",
        books.tenant.id, books.dimension_type("bank_account"),
    )  # fmt: skip
    found: UUID = row["id"]
    return found


# ---------------------------------------------------------------- دامنهٔ شعبه


@pytest.mark.inv("INV-LED-38")
async def test_inv_led_38_a_branch_clerk_writes_only_in_that_branch(books: Books) -> None:
    """شعبهٔ سرسند و تک‌تک سطرها سنجیده می‌شود؛ سند بی‌شعبه مال همهٔ شرکت است و کاربر یک شعبه آن را نمی‌سازد."""
    first, second = add_branch(books, "b1"), add_branch(books, "b2")
    member = clerk(books, *WRITERS, branch=[first])
    good = draft(books, branch_id=first)
    saved = await drafted(books, good, member)
    assert (await submit(books, saved, member)).outcome == "posted"
    crossing = draft(
        books,
        side(books.account(SUSPENSE), 5),
        side(books.account("7205"), 0, 5, branch_id=str(second)),
        branch_id=first,
    )
    cases = {"/branch_id": draft(books), "/lines/1/branch_id": crossing}
    for pointer, cmd in cases.items():
        for call in (DRAFTS.create_draft, DRAFTS.validate):
            async with books.write(member) as uow:
                refused = await refusal(uow, call(uow, cmd))
            assert _at(refused) == [(pointer, ErrorCode.AUTH_FORBIDDEN.value)]
    theirs = await drafted(books, crossing)
    for change in (DRAFTS.submit, DRAFTS.discard_draft):
        async with books.write(member) as uow:
            refused = await refusal(uow, change(uow, theirs.id, theirs.row_version))
        assert refused is not None
        assert refused.code is ErrorCode.LEDGER_JOURNAL_NOT_FOUND


async def test_creating_is_not_posting(books: Books) -> None:
    writer = clerk(books, READ, CREATE)
    saved = await drafted(books, by=writer)
    async with books.write(writer) as uow:
        refused = await refusal(uow, DRAFTS.submit(uow, saved.id, saved.row_version))
    assert refused is not None
    assert refused.code is ErrorCode.AUTH_FORBIDDEN
    assert (await submit(books, saved, clerk(books, READ, POST))).outcome == "posted"


# ---------------------------------------------------------------- رونوشت


async def test_a_copy_is_a_new_draft_of_today(books: Books) -> None:
    saved = await drafted(books, draft(books, journal_date=NOWRUZ_1405, journal_type="adjustment"))
    await submit(books, saved)
    async with books.write() as uow:
        copied = await DRAFTS.copy_to_draft(uow, saved.id)
    assert copied.id != saved.id
    assert (copied.journal_date, copied.journal_type, copied.description) == (AZAR, "adjustment", "سند آزمون")
    assert [(entry.account_code, entry.debit, entry.credit) for entry in copied.lines] == [
        ("1305", Decimal(100), Decimal(0)),
        ("7205", Decimal(0), Decimal(100)),
    ]
    assert (await submit(books, copied)).outcome == "posted"


async def test_the_copy_of_a_mirror_keeps_what_fits_of_its_text(books: Books) -> None:
    """شرح سند آینه «برگشت: » به‌علاوهٔ شرح اصل است و برای پیش‌نویس بلند می‌شود؛ رونوشتش باید همچنان ساخته شود."""
    original, voided = [await drafted(books, draft(books, description="ش" * 1000)) for _ in range(2)]
    for saved in (original, voided):
        assert (await submit(books, saved)).outcome == "posted"
    async with books.write() as uow:
        reversal = await DRAFTS.reverse(uow, original.id, on=AZAR)
        void = await DRAFTS.void(uow, voided.id, reason="اشتباه در حساب")
    for mirror in (reversal, void):
        async with books.write() as uow:
            copied = await DRAFTS.copy_to_draft(uow, mirror.journal_id)
        text = journal(books, mirror.journal_id)["description"]
        assert len(text) >= 1000
        assert copied.description == text[:1000]


async def test_a_reversed_copy_cancels_the_original_at_its_own_rate(books: Books) -> None:
    """رونوشت قرینه نرخ اصل را نگه می‌دارد؛ رونوشت عادی نرخ روز خودش را می‌گیرد. سطر گرد کردن هیچ‌کدام رونوشت نمی‌شود."""
    bank = value("bank_account", _bank(books))
    async with books.write() as uow:
        await FxRateService().set_rate(uow, "official", "USD", AZAR - timedelta(days=10), Decimal("333333.333"))
        await FxRateService().set_rate(uow, "official", "USD", AZAR, Decimal(500_000))
    entries = [
        line(books.account("1102"), debit=Decimal("0.01"), currency="USD", dimensions=(bank,)),
        line(books.account("1102"), debit=Decimal("0.01"), currency="USD", dimensions=(bank,)),
        line(books.account("7205"), credit=Decimal("0.02"), currency="USD"),
    ]
    # 7205 فقط ریالی است؛ سند ارزی روی بانک و صندوق ارزی
    entries[2] = line(books.account("1102"), credit=Decimal("0.02"), currency="USD", dimensions=(bank,))
    result = await post(books, request(books.company_id, AZAR - timedelta(days=10), entries))
    kinds = [row["line_kind"] for row in lines(books, result.journal_id)]
    assert kinds == ["normal", "normal", "normal", "rounding"]
    async with books.write() as uow:
        mirror = await DRAFTS.copy_to_draft(uow, result.journal_id, DraftCopy(reversed_sides=True))
        plain = await DRAFTS.copy_to_draft(uow, result.journal_id)
    assert [entry.exchange_rate for entry in plain.lines] == [None, None, None]
    assert [(entry.debit, entry.credit) for entry in mirror.lines] == [
        (0, Decimal("0.01")), (0, Decimal("0.01")), (Decimal("0.02"), 0),
    ]  # fmt: skip
    done = await submit(books, mirror)
    assert done.outcome == "posted"
    assert books.balance(books.account("1102")) == 0
    assert books.balance(books.account("7303")) == 0


async def test_the_date_of_a_copy_can_be_chosen(books: Books) -> None:
    saved = await drafted(books)
    on = date(2026, 12, 1)
    async with books.write() as uow:
        copied = await DRAFTS.copy_to_draft(uow, saved.id, DraftCopy(journal_date=on, description="از روی دیروز"))
    assert (copied.journal_date, copied.description) == (on, "از روی دیروز")
