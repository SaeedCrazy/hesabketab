"""چرخهٔ سند: پیش‌نویس ← موقت ← قطعی یا باطل، و بررسی یک‌باره (INV-LED-09)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support.concurrency import failures, race
from tests.support.ledger import Books, refusal
from tests.support.tenants import Member
from tests.support.vouchers import (
    AZAR,
    DRAFTS,
    READ,
    WRITERS,
    add_branch,
    as_update,
    clerk,
    denied,
    draft,
    drafted,
    finalize,
    journal,
    robot,
    submit,
)

from hesabketab.core.api import SodRuleIn, SodService
from hesabketab.kernel.http.db_errors import map_db_error
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.journals import JournalOut

pytestmark = pytest.mark.db
REVIEW = "ledger.journal.review"
TWO_PEOPLE = SodRuleIn(
    code="ledger.journal.create_post", name="سازنده ثبت نکند", kind="distinct_actor",
    subject_type="ledger.journal", action_a="create", action_b="post",
)  # fmt: skip


async def posted(books: Books, by: Member | None = None, **more: Any) -> UUID:
    saved = await drafted(books, draft(books, **more), by)
    assert (await submit(books, saved, by)).outcome == "posted"
    return saved.id


async def review(books: Books, journal_id: UUID, by: Member | None = None, **ctx: object) -> ErrorCode | None:
    async with books.write(by, **ctx) as uow:
        refused = await refusal(uow, DRAFTS.mark_reviewed(uow, journal_id))
    return refused.code if refused else None


async def sending(books: Books, saved: JournalOut, by: Member, **ctx: Any) -> ErrorCode | None:
    """ارسال پیش‌نویس: کد خطا، یا `None` وقتی سند ثبت شد."""
    async with books.write(by, **ctx) as uow:
        refused = await refusal(uow, DRAFTS.submit(uow, saved.id, saved.row_version))
    if refused is None:
        assert journal(books, saved.id)["status"] == "temporary"
    return refused.code if refused else None


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_a_voucher_is_reviewed_once_by_somebody_else(books: Books) -> None:
    journal_id = await posted(books)
    assert await review(books, journal_id) is ErrorCode.SOD_VIOLATION
    [denied] = books.audits("core.sod.violation", journal_id)
    assert denied["outcome"] == "denied"
    reviewer = clerk(books, READ, REVIEW)
    assert await review(books, journal_id, reviewer) is None
    row = journal(books, journal_id)
    assert (row["reviewed_by"], row["status"]) == (reviewer.user_id, "temporary")
    assert row["reviewed_at"] is not None
    assert await review(books, journal_id, reviewer) is ErrorCode.LEDGER_JOURNAL_ALREADY_REVIEWED
    assert len(books.audits("ledger.journal.reviewed", journal_id)) == 1


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_a_key_does_not_review_for_its_maker(books: Books) -> None:
    """سندی که با کلید API ثبت شده را سازندهٔ کلید بررسی نمی‌کند: سند کار خودش است."""
    maker = clerk(books, READ, REVIEW)
    member, service = await robot(books, maker, *WRITERS)
    async with books.write(member, principal=service) as uow:
        saved = await DRAFTS.create_draft(uow, draft(books))
        await DRAFTS.submit(uow, saved.id, saved.row_version)
    assert await review(books, saved.id, maker) is ErrorCode.SOD_VIOLATION
    assert await review(books, saved.id, clerk(books, READ, REVIEW)) is None


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_two_reviewers_at_once(books: Books) -> None:
    journal_id = await posted(books)
    reviewers = [clerk(books, READ, REVIEW) for _ in range(3)]

    async def mark(index: int) -> None:
        async with books.write(reviewers[index]) as uow:
            await DRAFTS.mark_reviewed(uow, journal_id)

    refused = failures(await race(3, mark))
    assert [error.code for error in refused if isinstance(error, ProblemError)] == [
        ErrorCode.LEDGER_JOURNAL_ALREADY_REVIEWED
    ] * 2


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_only_a_temporary_voucher_is_reviewed(books: Books) -> None:
    """پیش‌نویس، سند باطل و سند قطعی بررسی نمی‌شود."""
    reviewer = clerk(books, READ, REVIEW)
    saved = await drafted(books)
    assert await review(books, saved.id, reviewer) is ErrorCode.LEDGER_JOURNAL_NOT_FOUND
    voided, permanent = await posted(books), await posted(books)
    async with books.write() as uow:
        await DRAFTS.void(uow, voided, reason="اشتباه در حساب")
    finalize(books, AZAR)
    assert (journal(books, permanent)["status"], journal(books, permanent)["permanent_no"]) == ("permanent", 1)
    for journal_id in (voided, permanent):
        assert await review(books, journal_id, reviewer) is ErrorCode.STATE_INVALID_TRANSITION


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_who_may_review(books: Books) -> None:
    branch, other = add_branch(books, "b1"), add_branch(books, "b2")
    journal_id = await posted(books, branch_id=branch)
    assert await review(books, journal_id, clerk(books, READ)) is ErrorCode.AUTH_FORBIDDEN
    outsider = clerk(books, READ, REVIEW, branch=[other])
    assert await review(books, journal_id, outsider) is ErrorCode.LEDGER_JOURNAL_NOT_FOUND
    assert await review(books, uuid4()) is ErrorCode.LEDGER_JOURNAL_NOT_FOUND
    reviewer = clerk(books, READ, REVIEW, branch=[branch])
    assert await review(books, journal_id, reviewer, actor_via="assistant") is (
        ErrorCode.ASSISTANT_PRINCIPAL_WRITE_FORBIDDEN
    )
    assert await review(books, journal_id, reviewer) is None


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_no_state_is_skipped(books: Books) -> None:
    """نقش برنامه هم در پایگاه داده نه سند را بی شماره قطعی می‌کند، نه باطل را زنده، نه موقت را بی آینه باطل."""
    journal_id = await posted(books)
    voided = await posted(books)
    async with books.write() as uow:
        await DRAFTS.void(uow, voided, reason="اشتباه در حساب")
    jumps = {
        journal_id: ("status = 'permanent'", "status = 'voided', void_reason = 'بی آینه'", "status = 'draft'"),
        voided: ("status = 'temporary'", "status = 'permanent'"),
    }
    for target, changes in jumps.items():
        for change in changes:
            denied(books, (f"UPDATE ledger.journal SET {change} WHERE id = %s", (target,)))
    # بررسی یک بار است: کسی نام خودش را جای بررسی‌کنندهٔ پیشین نمی‌نشاند
    reviewer = clerk(books, READ, REVIEW)
    assert await review(books, journal_id, reviewer) is None
    again = ("UPDATE ledger.journal SET reviewed_by = %s WHERE id = %s", (books.tenant.owner.user_id, journal_id))
    assert map_db_error(denied(books, again)).code is ErrorCode.LEDGER_JOURNAL_IMMUTABLE
    assert journal(books, journal_id)["reviewed_by"] == reviewer.user_id
    assert journal(books, journal_id)["status"] == "temporary"
    assert journal(books, voided)["status"] == "voided"


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_the_rule_of_two_people_for_posting(books: Books) -> None:
    """کسب‌وکاری که قاعدهٔ «سازنده ثبت نکند» را روشن کرده است، حتی بی سیاست تأیید دو نفر می‌خواهد."""
    async with books.write() as uow:
        await SodService().create_rule(uow, TWO_PEOPLE)
    writer = clerk(books, *WRITERS)
    saved = await drafted(books, by=writer)
    async with books.write(writer) as uow:
        refused = await refusal(uow, DRAFTS.submit(uow, saved.id, saved.row_version))
    assert refused is not None
    assert refused.code is ErrorCode.SOD_VIOLATION
    assert (await submit(books, saved, clerk(books, *WRITERS))).outcome == "posted"

    # کسی که محتوا را عوض کرده هم سازندهٔ آن است: پیش‌نویس همکار راه دور زدن قاعده نیست
    saved = await drafted(books, by=clerk(books, *WRITERS))
    async with books.write(writer) as uow:
        saved = await DRAFTS.update_draft(uow, saved.id, as_update(draft(books, amount=900)), saved.row_version)
    assert await sending(books, saved, writer) is ErrorCode.SOD_VIOLATION
    assert await sending(books, saved, clerk(books, *WRITERS)) is None


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_a_key_does_not_post_for_its_maker(books: Books) -> None:
    """کلید API دست سازندهٔ خودش است: نه کلید سندی را که او نوشته ثبت می‌کند، نه او سندی را که کلیدش نوشته."""
    async with books.write() as uow:
        await SodService().create_rule(uow, TWO_PEOPLE)
    writer = clerk(books, *WRITERS)
    key, service = await robot(books, writer, *WRITERS)
    stranger, foreign = await robot(books, clerk(books, *WRITERS), *WRITERS)
    own, by_key = await drafted(books, by=writer), await drafted(books, by=key, principal=service)
    assert await sending(books, own, key, principal=service) is ErrorCode.SOD_VIOLATION
    assert await sending(books, by_key, key, principal=service) is ErrorCode.SOD_VIOLATION
    assert await sending(books, by_key, writer) is ErrorCode.SOD_VIOLATION
    assert await sending(books, own, stranger, principal=foreign) is None
    assert await sending(books, by_key, clerk(books, *WRITERS)) is None


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_the_rule_of_two_people_can_only_warn(books: Books) -> None:
    """قاعدهٔ هشدار جلوی ثبت را نمی‌گیرد، ولی نام ویرایش‌کننده‌ای که خودش ثبت کرد در ممیزی می‌ماند."""
    async with books.write() as uow:
        await SodService().create_rule(uow, TWO_PEOPLE.model_copy(update={"enforcement": "warn"}))
    writer, saved = clerk(books, *WRITERS), await drafted(books)
    async with books.write(writer) as uow:
        saved = await DRAFTS.update_draft(uow, saved.id, as_update(draft(books, amount=900)), saved.row_version)
    assert await sending(books, saved, writer) is None
    [warned] = books.audits("core.sod.warned")
    assert warned["details"]["actor_user_id"] == str(writer.user_id)
