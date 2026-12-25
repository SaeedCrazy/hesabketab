"""فایل پیوست سند (INV-ATT-03): با ثبت سند قفل می‌شود، با حذف پیش‌نویس رها، و دیدنش همان دیدن سند است."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from tests.support.approvals import approver_role, decide, holder, make_policy, step
from tests.support.attachments import FILES, LINKS, Desk, desk_for
from tests.support.ledger import Books, behind, once, version
from tests.support.tenants import Member
from tests.support.vouchers import DRAFTS, READ, WRITERS, add_branch, clerk, count, draft, drafted, submit

from hesabketab.core.api.attachments import AttachmentLinkIn, AttachmentService
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.settings import Settings
from hesabketab.ledger.api.drafts import SubmitOut
from hesabketab.ledger.api.journals import JournalOut, JournalQuery

pytestmark = pytest.mark.db
JOURNALS = "/api/v1/ledger/journals"
FILE_RIGHTS = ("core.attachment.read", "core.attachment.upload")


@pytest.fixture
async def desk(books: Books, app_settings: Settings, db_router: DbRouter, tmp_path: Path) -> AsyncIterator[Desk]:
    async with desk_for(app_settings, books.db, db_router, books.tenant, tmp_path) as ready:
        yield ready


async def attach(api: httpx.AsyncClient, file: UUID, voucher: UUID) -> httpx.Response:
    return await api.post(f"{FILES}/{file}/links", json={"owner_type": "ledger.journal", "owner_id": str(voucher)})


def seen(voucher: JournalOut) -> dict[str, str]:
    return version({"row_version": voucher.row_version})


def refused(answer: httpx.Response) -> tuple[int, Any]:
    return answer.status_code, answer.json()["code"]


@pytest.mark.inv("INV-ATT-03")
async def test_inv_att_03_posting_locks_the_files_of_a_voucher(books: Books, desk: Desk) -> None:
    """پیش از ثبت پیوست آزاد است؛ پس از ثبت نه کنده می‌شود، نه فایلش پاک می‌شود و نه فایل تازه‌ای می‌گیرد."""
    api, file, voucher = await desk.api(), await desk.stored(), await drafted(books)
    first = await attach(api, file, voucher.id)
    assert first.status_code == 201, first.text
    assert (await api.delete(f"{LINKS}/{first.json()['id']}")).status_code == 204
    link = (await attach(api, file, voucher.id)).json()
    sent = await api.post(f"{JOURNALS}/{voucher.id}/submit", headers=once() | seen(voucher))
    assert sent.json()["outcome"] == "posted", sent.text
    assert refused(await api.delete(f"{LINKS}/{link['id']}")) == (403, "core.auth.forbidden")
    assert refused(await api.delete(f"{FILES}/{file}", headers=desk.seen(file))) == (409, "core.attachment.locked")
    late = await attach(api, await desk.stored(b"a,b\n1,2\n", "late.csv"), voucher.id)
    assert refused(late) == (403, "core.auth.forbidden")
    assert (await api.get(f"{FILES}/{file}")).json()["links"][0]["is_locked"] is True


@pytest.mark.inv("INV-ATT-03")
async def test_inv_att_03_a_discarded_draft_lets_its_files_go(books: Books, desk: Desk) -> None:
    api, file, voucher = await desk.api(), await desk.stored(), await drafted(books)
    assert (await attach(api, file, voucher.id)).status_code == 201
    assert (await api.delete(f"{JOURNALS}/{voucher.id}", headers=seen(voucher))).status_code == 204
    assert (await api.get(f"{FILES}/{file}")).json()["links"] == []
    assert (await api.delete(f"{FILES}/{file}", headers=desk.seen(file))).status_code == 204


@pytest.mark.inv("INV-ATT-03")
async def test_inv_att_03_no_file_moves_under_an_approver(books: Books, desk: Desk) -> None:
    """تأییدکننده همان مدارکی را می‌بیند که سند با آن‌ها ثبت می‌شود: از ارسال تا ثبت، پیوستی نه افزوده می‌شود، نه جدا و نه
    پاک."""
    role = approver_role(books.db, books.tenant)
    approver = holder(books.db, books.tenant, role).member
    await make_policy(books.tenant, step(role))
    api, file, voucher = await desk.api(), await desk.stored(), await drafted(books)
    link = (await attach(api, file, voucher.id)).json()
    late = await desk.stored(b"a,b\n1,2\n", "late.csv")
    sent = await api.post(f"{JOURNALS}/{voucher.id}/submit", headers=once() | seen(voucher))
    assert sent.json()["outcome"] == "pending_approval", sent.text

    async def nothing_moves() -> None:
        for answer in (
            await api.delete(f"{LINKS}/{link['id']}"),
            await attach(api, late, voucher.id),
            await api.delete(f"{FILES}/{file}", headers=desk.seen(file)),
        ):
            assert refused(answer) == (403, "core.auth.forbidden")
        assert desk.object_of(file).exists()

    await nothing_moves()
    await decide(approver, sent.json()["approval_request_id"])
    await nothing_moves()


@pytest.fixture
async def approver(books: Books) -> Member:
    role = approver_role(books.db, books.tenant, READ, *FILE_RIGHTS)
    await make_policy(books.tenant, step(role))
    return holder(books.db, books.tenant, role).member


async def send(books: Books, draft_id: UUID) -> SubmitOut:
    async with books.read() as uow:
        saved = await JournalQuery().get(uow, draft_id)
    return await submit(books, saved)


async def asked(books: Books, draft_id: UUID) -> UUID:
    sent = await send(books, draft_id)
    assert (sent.outcome, count(books, "journal")) == ("pending_approval", 0)
    assert sent.approval_request_id is not None
    return sent.approval_request_id


@asynccontextmanager
async def unfinished(books: Books, work: Callable[[UnitOfWork], Awaitable[None]]) -> AsyncIterator[Callable[[], None]]:
    """تراکنشی که کارش را کرده و هنوز تمام نشده است؛ آنچه برمی‌گردد آن را commit می‌کند."""
    done, go = asyncio.Event(), asyncio.Event()

    async def run() -> None:
        async with books.write() as uow:
            await work(uow)
            done.set()
            await go.wait()

    task = asyncio.create_task(run())
    await asyncio.wait({task, asyncio.create_task(done.wait())}, return_when=asyncio.FIRST_COMPLETED)
    try:
        yield go.set
    finally:
        go.set()
        await task


@pytest.mark.parametrize("vote", ["before", "after"])
@pytest.mark.inv("INV-ATT-03", "INV-LED-09")
async def test_inv_att_03_a_purged_file_takes_the_approval_with_it(
    books: Books, desk: Desk, approver: Member, vote: str
) -> None:
    """پایان دورهٔ نگهداری فایل، تنها راهی است که مدرک سندِ در راه از میان می‌رود. آن تأیید دیگر سند را ثبت نمی‌کند: مدرک
    دیگری دیده شده بود."""
    api, voucher = await desk.api(), await drafted(books)
    invoice, receipt = await desk.stored(), await desk.stored(b"a,b\n1,2\n", "receipt.csv")
    for file in (invoice, receipt):
        assert (await attach(api, file, voucher.id)).status_code == 201
    first = await asked(books, voucher.id)
    if vote == "before":
        await decide(approver, first)
    async with books.write() as uow:
        await AttachmentService().purge(uow, invoice)
    if vote == "after":
        await decide(approver, first)
    second = await asked(books, voucher.id)
    assert second != first
    await decide(approver, second)
    done = await send(books, voucher.id)
    assert (done.outcome, done.approval_request_id) == ("posted", second)
    [link] = (await api.get(f"{FILES}/{receipt}")).json()["links"]
    assert link["is_locked"] is True


@pytest.mark.inv("INV-ATT-03", "INV-LED-09")
async def test_inv_att_03_a_file_purged_while_the_voucher_is_posted(books: Books, desk: Desk, approver: Member) -> None:
    """پاک شدنی که درست میان خواندن تأیید و قفل شدن پیوست‌ها تمام شود، ثبت را برمی‌گرداند؛ سند بی مدرک به دفتر نمی‌رود."""
    api, file, voucher = await desk.api(), await desk.stored(), await drafted(books)
    assert (await attach(api, file, voucher.id)).status_code == 201
    await decide(approver, await asked(books, voucher.id))

    async def purge(uow: UnitOfWork) -> None:
        await AttachmentService().purge(uow, file)

    with pytest.raises(ProblemError) as caught:
        async with unfinished(books, purge) as commit:
            await behind(books, send(books, voucher.id), commit)
    assert caught.value.code is ErrorCode.CONCURRENCY_CONFLICT
    assert (count(books, "journal"), count(books, "journal_draft")) == (0, 1)
    await asked(books, voucher.id)


@pytest.mark.inv("INV-ATT-03")
async def test_inv_att_03_a_file_against_a_voucher_on_its_way(books: Books, desk: Desk, approver: Member) -> None:
    """پیوست و ارسال هم‌زمان به نوبت‌اند: یا فایل پیش از درخواست تأیید رسیده و جزو آن است، یا دیگر نمی‌رسد."""
    api, file, late = await desk.api(), await desk.stored(), await desk.stored(b"a,b\n1,2\n", "late.csv")
    voucher = await drafted(books)

    async def put(uow: UnitOfWork) -> None:
        await AttachmentService().attach(uow, file, AttachmentLinkIn(owner_type="ledger.journal", owner_id=voucher.id))

    async with unfinished(books, put) as commit:
        request_id = await behind(books, asked(books, voucher.id), commit)
    await decide(approver, request_id)
    assert (await send(books, voucher.id)).outcome == "posted"  # تأیید همان فایل را در بر داشت

    voucher = await drafted(books)
    async with books.write() as uow:
        sent = await DRAFTS.submit(uow, voucher.id, voucher.row_version)
        assert sent.outcome == "pending_approval"
        # ارسال هنوز تمام نشده است: پیوست منتظر نمی‌ماند، چون ارسال هم در پایان پیوست‌ها را قفل می‌کند
        busy = await asyncio.create_task(attach(api, late, voucher.id))
        assert refused(busy) == (409, "core.concurrency.locked")
    assert refused(await attach(api, late, voucher.id)) == (403, "core.auth.forbidden")


@pytest.mark.inv("INV-ATT-03", "INV-LED-09")
async def test_inv_att_03_a_file_deleted_against_a_voucher_on_its_way(
    books: Books, desk: Desk, approver: Member
) -> None:
    """حذف فایل و ارسال هم‌زمان به نوبت‌اند: یا فایل پیش از درخواست تأیید رفته و تأییدکننده آن را ندیده، یا دیگر پاک
    نمی‌شود."""
    api, file, kept = await desk.api(), await desk.stored(), await desk.stored(b"a,b\n1,2\n", "kept.csv")
    voucher = await drafted(books)
    assert (await attach(api, file, voucher.id)).status_code == 201

    async def delete(uow: UnitOfWork) -> None:
        await AttachmentService().delete(uow, file, desk.row(file)["row_version"])

    async with unfinished(books, delete) as commit:
        request_id = await behind(books, asked(books, voucher.id), commit)
    await decide(approver, request_id)
    assert (await send(books, voucher.id)).outcome == "posted"

    voucher = await drafted(books)
    assert (await attach(api, kept, voucher.id)).status_code == 201
    async with books.write() as uow:
        assert (await DRAFTS.submit(uow, voucher.id, voucher.row_version)).outcome == "pending_approval"
        busy = await asyncio.create_task(api.delete(f"{FILES}/{kept}", headers=desk.seen(kept)))
        assert refused(busy) == (409, "core.concurrency.locked")
    assert refused(await api.delete(f"{FILES}/{kept}", headers=desk.seen(kept))) == (403, "core.auth.forbidden")


@pytest.mark.inv("INV-LED-38")
async def test_inv_led_38_a_file_is_seen_with_its_voucher(books: Books, desk: Desk) -> None:
    """فایل سند شعبهٔ دیگر دیده نمی‌شود؛ کسی که سند را فقط می‌خواند چیزی به آن نمی‌چسباند."""
    own, other = add_branch(books, "b1"), add_branch(books, "b2")
    there = await drafted(books, draft(books, branch_id=other))
    here = await drafted(books, draft(books, branch_id=own))
    owner, files = await desk.api(), [await desk.stored(), await desk.stored(b"a,b\n1,2\n", "b.csv")]
    for file, voucher in zip(files, (here, there), strict=True):
        assert (await attach(owner, file, voucher.id)).status_code == 201
    member = await desk.api(clerk(books, *WRITERS, *FILE_RIGHTS, branch=[own]))
    assert [(await member.get(f"{FILES}/{file}")).status_code for file in files] == [200, 404]
    spare = (await member.post(FILES, content=b"c,d\n", headers={"X-HK-File-Name": "c.csv"})).json()["id"]
    assert (await attach(member, spare, there.id)).status_code == 422  # همان پاسخ سندی که نیست
    assert (await attach(member, spare, here.id)).status_code == 201
    reader = await desk.api(clerk(books, READ, *FILE_RIGHTS))
    mine = (await reader.post(FILES, content=b"e,f\n", headers={"X-HK-File-Name": "e.csv"})).json()["id"]
    assert (await attach(reader, mine, here.id)).status_code == 403
