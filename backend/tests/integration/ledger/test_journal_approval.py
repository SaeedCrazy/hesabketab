"""تأیید سند دستی: تأیید فقط برای همان محتواست و هیچ راهی از کنارش نمی‌گذرد (INV-LED-09، INV-AUTHZ-08)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from tests.support.approvals import APPROVALS, approver_role, decide, holder, make_policy, overdue, read_request, step
from tests.support.concurrency import failures, race
from tests.support.fake_module import FakeInvoice, FakeInvoiceModule
from tests.support.ledger import Books, refusal
from tests.support.tenants import Member
from tests.support.vouchers import (
    AZAR,
    CREATE,
    DRAFTS,
    LEDGER,
    READ,
    SUSPENSE,
    WRITERS,
    as_update,
    clerk,
    count,
    draft,
    drafted,
    journal,
    lines,
    robot,
    side,
    submit,
)

from hesabketab.core.api.approvals import DecisionIn
from hesabketab.core.api.approvals_policies import ApprovalPolicyPatch, ApprovalPolicyService
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.drafts import DraftCopy
from hesabketab.ledger.api.journals import JournalOut, JournalQuery
from hesabketab.ledger.api.rates import FxRateService

pytestmark = pytest.mark.db


@dataclass(frozen=True)
class Office:
    """دفتری که سند دستی‌اش تأیید می‌خواهد، با یک نویسنده و یک تأییدکنندهٔ جدا."""

    books: Books
    writer: Member
    approver: Member
    role: UUID


@pytest.fixture
async def office(books: Books) -> Office:
    role = approver_role(books.db, books.tenant, READ, CREATE)
    await make_policy(books.tenant, step(role))
    return Office(books, clerk(books, *WRITERS), holder(books.db, books.tenant, role).member, role)


async def asked(office: Office, saved: JournalOut) -> UUID:
    """ارسالی که درخواست تأیید می‌سازد."""
    done = await submit(office.books, saved, office.writer)
    assert (done.outcome, done.posting) == ("pending_approval", None)
    assert done.approval_request_id is not None
    return done.approval_request_id


async def current(books: Books, draft_id: UUID) -> JournalOut:
    async with books.read() as uow:
        return await JournalQuery().get(uow, draft_id)


async def needs_a_new_approval(office: Office, draft_id: UUID, first: UUID) -> UUID:
    """ارسال دوباره سند را ثبت نمی‌کند و درخواستی تازه می‌سازد."""
    second = await asked(office, await current(office.books, draft_id))
    assert second != first
    assert count(office.books, "journal") == 0
    return second


# ---------------------------------------------------------------- راه درست


@pytest.mark.inv("INV-LED-09", "INV-AUTHZ-08")
async def test_inv_led_09_posting_waits_for_the_approval(office: Office) -> None:
    books = office.books
    saved = await drafted(books, draft(books, amount=5000), office.writer)
    request_id = await asked(office, saved)
    waiting = await current(books, saved.id)
    assert (waiting.status, waiting.approval_request_id) == ("pending_approval", request_id)
    assert await asked(office, waiting) == request_id  # ارسال دوباره درخواست دوم نمی‌سازد

    shown = await read_request(office.approver, request_id)
    assert (shown.amount, shown.currency) == (Decimal(5000), "IRR")
    assert shown.subject_ref == "1405-09-01 سند آزمون"
    await decide(office.approver, request_id)
    assert count(books, "journal") == 0  # تأیید خودش چیزی در دفتر نمی‌نشاند
    approved = await current(books, saved.id)
    assert approved.status == "approved"

    done = await submit(books, approved, office.writer)
    assert (done.outcome, done.approval_request_id) == ("posted", request_id)
    row = journal(books, saved.id)
    assert (row["approval_request_id"], row["posted_by"]) == (request_id, office.writer.user_id)
    [decided] = books.audits("ledger.journal_draft.decided", saved.id)
    assert decided["details"] == {"outcome": "approved", "approval_request_id": str(request_id)}


@pytest.mark.parametrize("ending", ["reject", "cancel", "expire"])
@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_without_an_approval_the_draft_returns_to_editing(office: Office, ending: str) -> None:
    books = office.books
    saved = await drafted(books, by=office.writer)
    request_id = await asked(office, saved)
    if ending == "reject":
        await decide(office.approver, request_id, "reject", comment="حساب اشتباه است")
    elif ending == "cancel":
        async with books.write(office.writer) as uow:
            await APPROVALS.cancel(uow, request_id, "اشتباه فرستادم")
    else:
        overdue(books.db, request_id)
        async with books.write() as uow:
            await APPROVALS.expire_overdue(uow)
    back = await current(books, saved.id)
    assert (back.status, back.approval_request_id) == ("editing", None)
    await needs_a_new_approval(office, saved.id, request_id)


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_only_amounts_above_the_threshold_wait(books: Books) -> None:
    """حد سیاست با جمع بدهکار سند سنجیده می‌شود؛ شکستن سند به چند سطر کوچک آن را پایین نمی‌آورد."""
    role = approver_role(books.db, books.tenant)
    holder(books.db, books.tenant, role)
    await make_policy(books.tenant, step(role), min_amount="1000")
    assert (await submit(books, await drafted(books, draft(books, amount=999)))).outcome == "posted"
    pieces = [side(books.account(SUSPENSE), 100) for _ in range(10)]
    split = draft(books, *pieces, side(books.account("7205"), 0, 1000))
    assert (await submit(books, await drafted(books, split))).outcome == "pending_approval"


# ---------------------------------------------------------------- محتوای عوض‌شده


type Change = Callable[[Office, JournalOut], Awaitable[None]]


async def _edit(office: Office, saved: JournalOut, **changes: object) -> None:
    async with office.books.write(office.writer) as uow:
        await DRAFTS.update_draft(
            uow, saved.id, as_update(draft(office.books, amount=50), **changes), saved.row_version
        )


async def _the_same_text(office: Office, saved: JournalOut) -> None:
    """ویرایش و برگرداندن: محتوا همان است، ولی تأیید برای نسخهٔ دیگری بود."""
    await _edit(office, saved, description="متن دیگر")
    await _edit(office, await current(office.books, saved.id))


CHANGES: dict[str, Change] = {
    "description": lambda office, saved: _edit(office, saved, description="شرح دیگر"),
    "date": lambda office, saved: _edit(office, saved, journal_date=AZAR - timedelta(days=1)),
    "type": lambda office, saved: _edit(office, saved, journal_type="adjustment"),
    "amount": lambda office, saved: _edit(office, saved, lines=draft(office.books, amount=51).model_dump()["lines"]),
    "edited and put back": _the_same_text,
}


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.inv("INV-LED-09", "INV-AUTHZ-08")
async def test_inv_led_09_a_draft_changed_after_the_approval_is_not_posted(office: Office, change: str) -> None:
    saved = await drafted(office.books, draft(office.books, amount=50), office.writer)
    request_id = await asked(office, saved)
    await decide(office.approver, request_id)
    approved = await current(office.books, saved.id)
    await CHANGES[change](office, approved)
    back = await current(office.books, saved.id)
    assert (back.status, back.approval_request_id) == ("editing", None)
    await needs_a_new_approval(office, saved.id, request_id)


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_a_row_changed_behind_the_service_is_not_posted(office: Office) -> None:
    """حتی دستکاری مستقیم سطر پیش‌نویس تأییدشده، بی دست زدن به وضعیتش، سند را ثبت نمی‌کند."""
    books = office.books
    saved = await drafted(books, draft(books, amount=50), office.writer)
    request_id = await asked(office, saved)
    await decide(office.approver, request_id)
    with books.db.admin() as conn:
        conn.execute(
            "UPDATE ledger.journal_draft_line SET debit_txn = debit_txn * 10, credit_txn = credit_txn * 10"
            " WHERE draft_id = %s",
            (saved.id,),
        )
    await needs_a_new_approval(office, saved.id, request_id)


def _bank(books: Books) -> dict[str, UUID]:
    [bank] = books.rows(
        "INSERT INTO ledger.dimension_value (tenant_id, dimension_type_id, code, name, source_module, source_entity_id)"
        " VALUES (%s, %s, 'BANK1', 'بانک ارزی', 'treasury', uuidv7()) RETURNING id",
        books.tenant.id, books.dimension_type("bank_account"),
    )  # fmt: skip
    return {"bank_account": bank["id"]}


async def _rates(books: Books, on: date, **rates: int) -> None:
    async with books.write() as uow:
        for currency, rate in rates.items():
            await FxRateService().set_rate(uow, "official", currency, on, Decimal(rate))


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_a_new_day_rate_needs_a_new_approval(office: Office) -> None:
    """تأییدکننده مبلغ ریالی را دیده است؛ نرخ تازه مبلغ دیگری در دفتر می‌نشاند."""
    books = office.books
    where: dict[str, Any] = {"currency": "USD", "dimensions": _bank(books)}
    entries = (side(books.account("1102"), 10, **where), side(books.account("1102"), 0, 10, **where))
    await _rates(books, AZAR - timedelta(days=1), USD=600_000)
    saved = await drafted(books, draft(books, *entries), office.writer)
    request_id = await asked(office, saved)
    await decide(office.approver, request_id)
    await _rates(books, AZAR, USD=700_000)
    second = await needs_a_new_approval(office, saved.id, request_id)
    assert (await read_request(office.approver, second)).amount == Decimal(7_000_000)


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_new_rates_with_the_same_total_need_a_new_approval(office: Office) -> None:
    """دلار گران و یورو ارزان می‌شود و جمع سند همان می‌ماند، ولی سهم ریالی هر سطر دیگر آن نیست که تأیید شده بود."""
    books, bank = office.books, _bank(office.books)
    entries = (
        side(books.account("1102"), 10, currency="USD", dimensions=bank),
        side(books.account("1102"), 10, currency="EUR", dimensions=bank),
        side(books.account(SUSPENSE), 0, 14_000_000),
    )
    await _rates(books, AZAR - timedelta(days=1), USD=600_000, EUR=800_000)
    saved = await drafted(books, draft(books, *entries), office.writer)
    request_id = await asked(office, saved)
    await decide(office.approver, request_id)
    await _rates(books, AZAR, USD=700_000, EUR=700_000)
    second = await needs_a_new_approval(office, saved.id, request_id)
    amounts = [(await read_request(office.approver, each)).amount for each in (request_id, second)]
    assert amounts == [Decimal(14_000_000), Decimal(14_000_000)]
    await decide(office.approver, second)
    done = await submit(books, await current(books, saved.id), office.writer)
    assert (done.outcome, done.approval_request_id) == ("posted", second)
    assert [row["debit_base"] for row in lines(books, saved.id)] == [7_000_000, 7_000_000, 0]


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_editing_withdraws_the_open_request(office: Office) -> None:
    books = office.books
    saved = await drafted(books, draft(books, amount=50), office.writer)
    request_id = await asked(office, saved)
    await _edit(office, await current(books, saved.id), description="شرح دیگر")
    assert (await read_request(office.approver, request_id)).status == "cancelled"
    async with books.write(office.approver) as uow:
        refused = await refusal(uow, _late_vote(uow, request_id))
    assert refused is not None
    assert (await current(books, saved.id)).status == "editing"

    second = await asked(office, await current(books, saved.id))
    async with books.write(office.writer) as uow:
        await DRAFTS.discard_draft(uow, saved.id, (await JournalQuery().get(uow, saved.id)).row_version)
    assert (await read_request(office.approver, second)).status == "cancelled"


async def _late_vote(uow: UnitOfWork, request_id: UUID) -> object:
    return await APPROVALS.decide(uow, request_id, DecisionIn(step_no=1, decision="approve"))


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_editing_against_approving(office: Office) -> None:
    """ویرایش و تأیید هم‌زمان: بن‌بست نیست، و هر کدام زودتر برسد، سند با محتوای تأییدنشده ثبت‌شدنی نمی‌ماند."""
    books = office.books
    for round_no in range(6):
        saved = await drafted(books, draft(books, amount=50), office.writer)
        request_id = await asked(office, saved)
        waiting = await current(books, saved.id)

        async def act(index: int, waiting: JournalOut = waiting, request_id: UUID = request_id) -> None:
            if index:
                await decide(office.approver, request_id)
            else:
                await _edit(office, waiting, description="شرح دیگر")

        refused = failures(await race(2, act))
        assert len(refused) <= 1, round_no
        assert all(isinstance(error, ProblemError) for error in refused)
        after = await current(books, saved.id)
        # تأیید اول رسیده: ویرایش نسخهٔ کهنه دیده و رد شده، یا پس از آن سند را به ویرایش برگردانده است
        assert (after.status == "approved") == (after.description == "سند آزمون")
        if after.status == "approved":
            assert (await submit(books, after, office.writer)).outcome == "posted"
        else:
            assert (await submit(books, after, office.writer)).outcome == "pending_approval"


# ---------------------------------------------------------------- چه کسی تأیید می‌کند


async def _vote(books: Books, by: Member, request_id: UUID) -> ErrorCode | None:
    async with books.write(by) as uow:
        refused = await refusal(uow, _late_vote(uow, request_id))
    return refused.code if refused else None


@pytest.mark.inv("INV-LED-09", "INV-AUTHZ-08")
async def test_inv_led_09_no_author_approves_the_voucher(office: Office) -> None:
    """نه سازنده، نه فرستنده و نه کسی که میان راه ویرایش کرده است تأییدش نمی‌کند؛ هرچند نقش تأییدکننده دارد."""
    books = office.books
    creator, editor, sender = (holder(books.db, books.tenant, office.role).member for _ in range(3))
    saved = await drafted(books, draft(books, amount=50), creator)
    async with books.write(editor) as uow:
        await DRAFTS.update_draft(uow, saved.id, as_update(draft(books, amount=60)), saved.row_version)
    done = await submit(books, await current(books, saved.id))
    assert done.approval_request_id is not None
    for author in (creator, editor, books.tenant.owner):
        assert await _vote(books, author, done.approval_request_id) is ErrorCode.SOD_VIOLATION
    assert (await current(books, saved.id)).status == "pending_approval"
    assert await _vote(books, sender, done.approval_request_id) is None
    assert (await current(books, saved.id)).status == "approved"


@pytest.mark.inv("INV-LED-09", "INV-AUTHZ-08")
async def test_inv_led_09_a_key_does_not_hide_its_maker(office: Office) -> None:
    """پیش‌نویسی که با کلید API ساخته یا ویرایش شده را سازندهٔ همان کلید تأیید نمی‌کند."""
    books = office.books
    maker = holder(books.db, books.tenant, office.role).member
    by_robot, service = await robot(books, maker, *WRITERS)
    made = await drafted(books, draft(books, amount=50), by_robot, principal=service)
    edited = await drafted(books, draft(books, amount=50), office.writer)
    async with books.write(by_robot, principal=service) as uow:
        await DRAFTS.update_draft(uow, edited.id, as_update(draft(books, amount=60)), edited.row_version)
    for draft_id in (made.id, edited.id):
        request_id = await asked(office, await current(books, draft_id))
        assert await _vote(books, maker, request_id) is ErrorCode.SOD_VIOLATION
        assert await _vote(books, office.approver, request_id) is None


# ---------------------------------------------------------------- راه‌های دیگر


@pytest.mark.inv("INV-LED-09", "INV-AUTHZ-08")
async def test_inv_led_09_no_road_goes_round_the_approval(office: Office) -> None:
    """ساخت با کلید API، دستیار، رونوشت و فایل ورودی همه پیش‌نویس است و ارسالشان به همان دروازه می‌رسد."""
    books = office.books
    member, service = await robot(books, office.writer, *WRITERS)
    made = [
        await drafted(books, by=member, principal=service),
        await drafted(books, by=office.writer, actor_via="assistant"),
    ]
    async with books.write(office.writer) as uow:
        made.append(await DRAFTS.copy_to_draft(uow, made[0].id, DraftCopy()))
        made.append(await DRAFTS.copy_to_draft(uow, made[0].id, DraftCopy(reversed_sides=True)))
    for saved in made:
        await asked(office, saved)
    by_key = await drafted(books, by=member, principal=service)
    async with books.write(member, principal=service) as uow:
        assert (await DRAFTS.submit(uow, by_key.id, by_key.row_version)).outcome == "pending_approval"
    assert count(books, "journal") == 0


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_a_module_voucher_was_approved_with_its_own_document(office: Office) -> None:
    """سیاست سند دستی به سند ماژول‌ها کاری ندارد و ماژول هم نمی‌تواند سند دستی به نام دفتر کل ثبت کند."""
    books, module = office.books, FakeInvoiceModule()
    invoice = FakeInvoice(books.company_id, AZAR, Decimal(100), Decimal(10), books.account("1302"))
    async with books.write() as uow:
        await module.confirm(uow, invoice)
        disguised = module.posting(replace(invoice, id=books.company_id)).model_copy(update={"source_module": "ledger"})
        refused = await refusal(uow, LEDGER.post(uow, disguised))
    assert refused is not None
    assert [error.pointer for error in refused.errors or ()] == ["/source_module"]


@pytest.mark.inv("INV-LED-09")
async def test_inv_led_09_a_policy_made_later_still_holds(books: Books) -> None:
    """پیش‌نویسی که پیش از سیاست ساخته شده هم تأیید می‌خواهد؛ و سیاستی که خاموش شد دیگر جلوی سند تازه را نمی‌گیرد."""
    saved = await drafted(books)
    role = approver_role(books.db, books.tenant)
    holder(books.db, books.tenant, role)
    policy = await make_policy(books.tenant, step(role))
    assert (await submit(books, saved)).outcome == "pending_approval"
    async with books.write() as uow:
        off = ApprovalPolicyPatch(is_active=False)
        await ApprovalPolicyService().update(uow, policy.id, off, expected_version=policy.row_version)
    assert (
        await submit(books, await current(books, saved.id))
    ).outcome == "pending_approval"  # درخواست باز سر جایش است
    assert (await submit(books, await drafted(books))).outcome == "posted"
