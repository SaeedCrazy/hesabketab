"""دستیار فقط پیش‌نویس می‌سازد؛ ارسال، ابطال، برگشت، بررسی و ورود گروهی کار انسان است (INV-LED-44، INV-AUTHZ-08)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import date
from uuid import uuid4

import pytest
from tests.support.fake_module import line, request
from tests.support.ledger import Books, refusal
from tests.support.vouchers import (
    AZAR,
    DRAFTS,
    LEDGER,
    SUSPENSE,
    WRITERS,
    as_update,
    clerk,
    count,
    denied,
    draft,
    drafted,
    robot,
    submit,
)

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.ledger.api.journal_import import ImportDraftsIn
from hesabketab.ledger.api.journals import JournalQuery
from hesabketab.ledger.jobs.journal_import import import_drafts

pytestmark = pytest.mark.db


@pytest.mark.parametrize("via", ["assistant", "assistant_confirm"])
@pytest.mark.inv("INV-LED-44", "INV-AUTHZ-08")
async def test_inv_led_44_the_assistant_only_drafts(books: Books, via: str) -> None:
    """حتی تراکنشی که انسان در گفتگوی دستیار تأیید کرده سند ثبت نمی‌کند."""
    saved = await drafted(books, actor_via=via)
    assert saved.created_via == "assistant"
    own = await drafted(books)
    posted = await drafted(books)
    await submit(books, posted)
    on = date(2026, 11, 23)
    entries = [line(books.account(SUSPENSE), debit=5), line(books.account("7205"), credit=5)]

    file = ImportDraftsIn(company_id=books.company_id, attachment_id=uuid4(), amount_unit="IRR")
    forbidden: list[Callable[[UnitOfWork], Awaitable[object]]] = [
        lambda uow: DRAFTS.submit(uow, saved.id, saved.row_version),
        lambda uow: DRAFTS.submit(uow, own.id, own.row_version),
        lambda uow: DRAFTS.void(uow, posted.id, reason="اشتباه در حساب"),
        lambda uow: DRAFTS.reverse(uow, posted.id, on=on),
        lambda uow: DRAFTS.mark_reviewed(uow, posted.id),
        lambda uow: LEDGER.post(uow, request(books.company_id, AZAR, entries)),
        lambda uow: LEDGER.void(uow, posted.id, reason="اشتباه در حساب", caller_module="ledger"),
        lambda uow: LEDGER.reverse(uow, posted.id, on=on, caller_module="ledger"),
        lambda uow: import_drafts(uow, file),
    ]
    for number, call in enumerate(forbidden):
        async with books.write(actor_via=via) as uow:
            refused = await refusal(uow, call(uow))
        assert refused is not None, number
        assert refused.code is ErrorCode.ASSISTANT_PRINCIPAL_WRITE_FORBIDDEN, number
    assert count(books, "journal") == 1
    async with books.read() as uow:
        assert (await JournalQuery().get(uow, saved.id)).status == "editing"


@pytest.mark.inv("INV-LED-44")
async def test_inv_led_44_a_person_sends_what_the_assistant_wrote(books: Books) -> None:
    """پیش‌نویس دستیار را فقط انسانی که وارد شده می‌فرستد، نه یک کلید API؛ و منشأش پس از ویرایش هم می‌ماند."""
    saved = await drafted(books, actor_via="assistant")
    member, service = await robot(books, books.tenant.owner, *WRITERS)
    async with books.write(member, principal=service) as uow:
        refused = await refusal(uow, DRAFTS.submit(uow, saved.id, saved.row_version))
    assert refused is not None
    assert refused.code is ErrorCode.ASSISTANT_PRINCIPAL_WRITE_FORBIDDEN
    async with books.write(member, principal=service) as uow:  # رونوشت با کلید هم همان پیشنهاد دستیار است
        copied = await DRAFTS.copy_to_draft(uow, saved.id)
        again = await DRAFTS.copy_to_draft(uow, copied.id)
    assert (copied.created_via, again.created_via) == ("assistant", "assistant")
    async with books.write(member, principal=service) as uow:
        refused = await refusal(uow, DRAFTS.submit(uow, again.id, again.row_version))
    assert refused is not None
    assert refused.code is ErrorCode.ASSISTANT_PRINCIPAL_WRITE_FORBIDDEN
    async with books.write() as uow:  # رونوشت انسان کار خود اوست
        assert (await DRAFTS.copy_to_draft(uow, copied.id)).created_via == "copy"
    async with books.write() as uow:
        edited = await DRAFTS.update_draft(uow, saved.id, as_update(draft(books, amount=7)), saved.row_version)
    assert edited.created_via == "assistant"
    assert (await submit(books, edited, clerk(books, *WRITERS))).outcome == "posted"


@pytest.mark.inv("INV-LED-44", "INV-AUTHZ-08")
async def test_inv_led_44_the_database_says_no_too(books: Books) -> None:
    """اگر روزی سرویسی این سنجش را جا بیندازد، جدول‌های ثبت خودشان نوشتن دستیار را رد می‌کنند."""
    marked = ("SELECT set_config('app.actor_via', 'assistant', true)", ())
    for table in ("journal", "journal_line"):
        refused = denied(books, marked, (f"INSERT INTO ledger.{table} (tenant_id) VALUES (%s)", (books.tenant.id,)))
        assert "HK_ASSISTANT" in str(refused) or "actor_via" in str(refused), refused
