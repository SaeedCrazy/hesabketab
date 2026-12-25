"""پیوست: بارگذاری، پیوند، قفل و حذف (INV-ATT-01..03)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
import tracemalloc
from collections.abc import AsyncIterator
from datetime import UTC
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from tests.support.attachments import (
    CSV,
    DELETE,
    FILES,
    HTML,
    LINKS,
    MALWARE,
    OLE,
    PAPERS,
    PDF,
    PNG,
    READ,
    SVG,
    UPLOAD,
    Desk,
    desk_for,
    pieces,
    send,
    workbook,
)
from tests.support.authz import StandingRole
from tests.support.database import Database
from tests.support.runtime import rows
from tests.support.settings import scoped, store
from tests.support.sse import open_stream
from tests.support.tenants import Member, SeedTenant, add_member, ctx_for, set_status

from hesabketab.core.api import attachments
from hesabketab.core.api.attachments import AttachmentLinkIn, AttachmentService, OwnerRef
from hesabketab.core.api.settings import Level, SettingScope
from hesabketab.core.jobs.attachments import ATTACHMENT_CLEANUP, CleanupIn
from hesabketab.kernel.context import TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import ProblemError
from hesabketab.kernel.jobs import JobQueue
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db
SERVICE = AttachmentService()
MAX_SIZE = "core.attachment.max_size_bytes"


@pytest.fixture
async def desk(
    app_settings: Settings, db: Database, db_router: DbRouter, tenant_a: SeedTenant, tmp_path: Path
) -> AsyncIterator[Desk]:
    async with desk_for(app_settings, db, db_router, tenant_a, tmp_path) as ready:
        yield ready


def limit(db: Database, tenant: SeedTenant, size: int) -> None:
    with scoped(db, tenant.id) as conn:
        store(conn, tenant.id, MAX_SIZE, SettingScope(Level.TENANT), size)


def body_for(owner: OwnerRef, role: str = "attachment") -> dict[str, str]:
    return {"owner_type": owner.type, "owner_id": str(owner.id), "role": role}


# ---------------------------------------------------------------- بارگذاری


@pytest.mark.inv("INV-ATT-01")
async def test_a_file_is_stored_sealed_under_its_own_business(desk: Desk) -> None:
    """روی دیسک نه محتوا خواناست و نه نام؛ کلید شیء از سال و ماه و شناسه است، نه از نام فرستنده."""
    body = PDF + "مبلغ فاکتور".encode() * 60_000
    answer = await send(await desk.api(), body, "فاكتور ۱۲.pdf", type_="application/pdf")
    assert answer.status_code == 201, answer.text
    file = answer.json()
    row = desk.row(file["id"])
    month = row["created_at"].astimezone(UTC)
    assert row["object_key"] == f"t/{desk.tenant.id}/{month:%Y}/{month:%m}/{file['id']}"
    assert (file["file_name"], file["content_type"], file["status"]) == ("فاکتور ۱۲.pdf", "application/pdf", "uploaded")
    assert (file["size_bytes"], file["sha256"]) == (len(body), hashlib.sha256(body).hexdigest())
    assert file["uploaded_by"] == str(desk.tenant.owner.user_id)
    [stored] = desk.objects()
    assert stored == desk.object_of(file["id"])
    sealed = stored.read_bytes()
    assert len(sealed) > len(body)
    for piece in (b"%PDF", "فاکتور".encode(), "مبلغ".encode()):
        assert piece not in sealed
    assert "encryption" not in answer.text
    assert "object_key" not in answer.text


async def test_the_name_of_a_file_is_only_in_its_row(desk: Desk, caplog: pytest.LogCaptureFixture) -> None:
    """نام فایل گاهی نام و کد ملی شخص را دارد؛ در ممیزی، رویداد، کار و لاگ نمی‌آید."""
    name = "حقوق-زهرا.pdf"
    file = await desk.stored(name=name)
    traces = [
        *rows(desk.db, "SELECT row_to_json(a)::text AS t FROM core.audit_log a WHERE tenant_id = %s", desk.tenant.id),
        *rows(
            desk.db, "SELECT row_to_json(e)::text AS t FROM core.outbox_event e WHERE tenant_id = %s", desk.tenant.id
        ),
        *rows(desk.db, "SELECT row_to_json(j)::text AS t FROM core.job j WHERE tenant_id = %s", desk.tenant.id),
    ]
    assert any(str(file) in trace["t"] for trace in traces)
    assert not any("زهرا" in trace["t"] or "\\u0632" in trace["t"] for trace in traces)
    assert "زهرا" not in caplog.text
    assert "%D8%B2" not in caplog.text


@pytest.mark.parametrize(
    ("body", "name", "type_", "status", "code"),
    [
        (HTML, "a.pdf", "application/pdf", 415, "core.attachment.type_not_allowed"),
        (SVG, "logo.svg", "image/svg+xml", 415, "core.attachment.type_not_allowed"),
        (PDF, "a.html", "text/html", 422, "core.attachment.type_mismatch"),
        (PNG, "a.pdf", "application/pdf", 422, "core.attachment.type_mismatch"),
        (workbook(**{"xl/vbaProject.bin": b"x"}), "a.xlsm", None, 415, "core.attachment.type_not_allowed"),
        (
            OLE + "_VBA_PROJECT".encode("utf-16-le"),
            "a.xls",
            "application/vnd.ms-excel",
            415,
            "core.attachment.type_not_allowed",
        ),
        (OLE + "MsiPackage".encode("utf-16-le"), "setup.xls", None, 415, "core.attachment.type_not_allowed"),
        (b"", "a.pdf", "application/pdf", 422, "core.attachment.empty"),
    ],
    ids=["html-as-pdf", "svg", "pdf-as-html", "png-as-pdf", "macro", "old-excel", "installer", "empty"],
)
async def test_a_hostile_file_leaves_nothing_behind(
    desk: Desk, body: bytes, name: str, type_: str | None, status: int, code: str
) -> None:
    answer = await send(await desk.api(), body, name, type_=type_)
    assert (answer.status_code, answer.json()["code"]) == (status, code)
    assert desk.objects() == []
    assert desk.count("attachment") == 0
    assert desk.count("job") == 0


async def test_a_file_too_large_is_refused_before_it_is_read(desk: Desk) -> None:
    limit(desk.db, desk.tenant, 4096)
    read = 0

    async def body() -> AsyncIterator[bytes]:
        nonlocal read
        for piece in pieces(PDF + bytes(100_000), 1000):
            read += len(piece)
            yield piece

    api = await desk.api()
    refused = await send(api, body(), headers={"Content-Length": str(len(PDF) + 100_000)})
    assert (refused.status_code, refused.json()["code"]) == (413, "core.request.too_large")
    assert read == 0
    unstated = await send(api, body())  # بدنهٔ تکه‌تکه بی اندازه
    assert (unstated.status_code, unstated.json()["code"]) == (411, "core.attachment.length_required")
    assert read == 0
    lied = await send(api, body(), headers={"Content-Length": "10"})  # دروغ: بیشتر از گفته‌اش می‌فرستد
    assert (lied.status_code, lied.json()["code"]) == (413, "core.request.too_large")
    assert desk.objects() == []
    assert desk.count("attachment") == 0
    fits = await send(api, PDF + b" " * (4096 - len(PDF)))
    assert fits.status_code == 201, fits.text


@pytest.mark.parametrize("name", ["%", "%D8", "%ff%fe"])
async def test_a_name_that_is_not_utf8(desk: Desk, name: str) -> None:
    api = await desk.api()
    answer = await api.post(FILES, content=PDF, headers={"X-HK-File-Name": name})
    if name == "%":  # درصد تنها خودش نویسهٔ نام است
        assert answer.json()["file_name"] == "%.pdf"
        return
    assert (answer.status_code, answer.json()["code"]) == (422, "core.validation.failed")
    missing = await api.post(FILES, content=PDF)
    assert missing.status_code == 422


async def test_one_key_uploads_once(desk: Desk) -> None:
    api, key = await desk.api(), {"Idempotency-Key": str(uuid4())}
    first = await send(api, PDF, headers=dict(key))
    again = await send(api, PDF, headers=dict(key))
    assert (first.status_code, again.status_code) == (201, 201)
    assert first.json()["id"] == again.json()["id"]
    assert len(desk.objects()) == 1
    other = await send(api, PDF + b"%", headers=dict(key))
    assert other.status_code == 422
    assert len(desk.objects()) == 1


async def test_a_command_that_fails_leaves_no_object(desk: Desk) -> None:
    """سندی که پس از بارگذاری برمی‌گردد شیء بی‌صاحب نمی‌گذارد: یا همین‌جا پاک می‌شود یا کار روزانه برش می‌دارد."""

    async def broken() -> AsyncIterator[bytes]:
        yield PDF
        raise RuntimeError("the command broke")

    async with unit_of_work(ctx_for(desk.tenant.owner), TxMode.WRITE) as uow:
        with pytest.raises(RuntimeError, match="broke"):
            await SERVICE.upload(uow, stream=broken(), file_name="a.pdf")
    assert desk.objects() == []


async def test_uploading_needs_its_permission_in_that_company(
    desk: Desk, worker: Member, members_can: StandingRole
) -> None:
    company = str(desk.tenant.company_id)
    members_can({READ})
    api = await desk.api(worker)
    assert (await send(api, PDF)).status_code == 403
    members_can.within({UPLOAD: desk.tenant.company_id, READ: None})
    assert (await send(api, PDF)).status_code == 403  # سراسر کسب‌وکار
    assert (await send(api, PDF, params={"company_id": str(uuid4())})).status_code == 403
    inside = await send(api, PDF, params={"company_id": company})
    assert (inside.status_code, inside.json()["company_id"]) == (201, company)


async def test_a_suspended_business_takes_no_file(desk: Desk) -> None:
    api = await desk.api()
    set_status(desk.db, desk.tenant, TenantStatus.READ_ONLY)
    try:
        assert (await send(api, PDF)).status_code in {402, 403, 423}
    finally:
        set_status(desk.db, desk.tenant, TenantStatus.ACTIVE)
    assert desk.objects() == []


# ---------------------------------------------------------------- ماشین حالت


@pytest.mark.inv("INV-ATT-02")
async def test_a_scan_moves_a_file_step_by_step(desk: Desk) -> None:
    api = await desk.api()
    file = (await send(api, PDF)).json()["id"]
    assert (await api.get(f"{FILES}/{file}")).json()["status"] == "uploaded"
    async with open_stream(desk.edge.app, api, "/api/v1/events/stream?topics=attachment") as stream:
        assert await stream.next() is not None
        await desk.scan()
        told = await stream.next()
    assert told is not None
    assert told["data"] == {"topic": "attachment", "key": file, "version": None}
    seen = (await api.get(f"{FILES}/{file}")).json()
    assert seen["status"] == "clean"
    assert seen["scanned_at"] is not None
    row = desk.row(file)
    assert (row["av_engine"], row["av_signature_version"], row["av_result"]) == ("fake", "42", None)
    [event] = rows(desk.db, "SELECT payload FROM core.outbox_event WHERE event_type = 'core.attachment.scanned'"
                            " AND aggregate_id = %s", file)  # fmt: skip
    assert event["payload"] == {"attachment_id": file, "status": "clean"}


@pytest.mark.inv("INV-ATT-02")
async def test_content_and_size_never_change_after_upload(desk: Desk) -> None:
    file = await desk.stored()
    changes = [
        "sha256 = decode(repeat('00', 32), 'hex')",
        "size_bytes = 1",
        "object_key = object_key || 'x'",
        "status = 'uploaded'",
        "status = 'pending_upload'",
    ]
    for change in changes:
        async with unit_of_work(ctx_for(desk.tenant.owner), TxMode.WRITE) as uow:
            with pytest.raises(ProblemError):
                async with uow.savepoint():
                    await uow.session.execute(text(f"UPDATE core.attachment SET {change} WHERE id = :id"), {"id": file})


@pytest.mark.parametrize("trouble", ["none", "down", "fault", "half", "gone", "damaged"])
async def test_a_scan_without_an_answer_is_never_clean(desk: Desk, trouble: str) -> None:
    file = await desk.stored(PDF + bytes(700_000), scan=False)
    path = desk.object_of(file)
    if trouble == "down":
        desk.scanner.up = False
    elif trouble == "fault":
        desk.scanner.breaks = True
    elif trouble == "half":
        desk.scanner.reads_all = False
    elif trouble == "gone":
        path.unlink()
    elif trouble == "damaged":
        body = bytearray(path.read_bytes())
        body[-5] ^= 1
        path.write_bytes(body)
    expected = "clean" if trouble == "none" else "scan_failed"
    await desk.scan()
    row = desk.row(file)
    assert row["status"] == expected
    assert row["av_result"] == {
        "none": None, "down": "scanner_unavailable", "fault": "scanner_fault", "half": "incomplete",
        "gone": "unreadable", "damaged": "unreadable",
    }[trouble]  # fmt: skip


# ---------------------------------------------------------------- پیوند


@pytest.mark.inv("INV-ATT-03")
async def test_a_file_of_a_final_document_stays(desk: Desk) -> None:
    owner, api = desk.tenant.owner, await desk.api()
    paper, file = PAPERS.new(owner), await desk.stored()
    linked = await api.post(f"{FILES}/{file}/links", json=body_for(paper))
    assert linked.status_code == 201, linked.text
    link = linked.json()
    assert (link["owner_type"], link["owner_id"], link["is_locked"]) == (paper.type, str(paper.id), False)
    async with unit_of_work(ctx_for(owner), TxMode.WRITE) as uow:
        assert await SERVICE.lock_links(uow, paper) == 1
        assert await SERVICE.lock_links(uow, paper) == 0
    for refused in (
        await api.delete(f"{LINKS}/{link['id']}"),
        await api.delete(f"{FILES}/{file}", headers=desk.seen(file)),
    ):
        assert (refused.status_code, refused.json()["code"]) == (409, "core.attachment.locked")
    assert desk.object_of(file).exists()
    [kept] = (await api.get(f"{FILES}/{file}")).json()["links"]
    assert kept["is_locked"] is True
    # حتی کدی که از کنار سرویس رد شود
    for sql in ("DELETE FROM core.attachment_link WHERE id = :id",
                "UPDATE core.attachment_link SET is_locked = false WHERE id = :id"):  # fmt: skip
        async with unit_of_work(ctx_for(owner), TxMode.WRITE) as uow:
            with pytest.raises(ProblemError, match=r"core\.attachment\.locked"):
                async with uow.savepoint():
                    await uow.session.execute(text(sql), {"id": link["id"]})


@pytest.mark.inv("INV-ATT-03")
async def test_an_infected_file_links_to_nothing_new(desk: Desk) -> None:
    """فایلی که پیش از پایان اسکن به سند چسبیده و بعد آلوده درآمده: پیوندش می‌ماند تا دیده شود، ولی باز نمی‌شود."""
    owner, api = desk.tenant.owner, await desk.api()
    before, after = PAPERS.new(owner), PAPERS.new(owner)
    file = await desk.stored(PDF + MALWARE, scan=False)
    assert (await api.post(f"{FILES}/{file}/links", json=body_for(before))).status_code == 201
    await desk.scan()
    seen = (await api.get(f"{FILES}/{file}")).json()
    assert (seen["status"], len(seen["links"])) == ("infected", 1)
    late = await api.post(f"{FILES}/{file}/links", json=body_for(after))
    assert (late.status_code, late.json()["code"]) == (409, "core.attachment.infected")
    opened = await api.get(f"{FILES}/{file}/content")
    assert (opened.status_code, opened.json()["code"]) == (409, "core.attachment.infected")
    async with unit_of_work(ctx_for(owner), TxMode.READ) as uow:
        assert [f.status for f in (await SERVICE.of_owners(uow, [before, after]))[before]] == ["infected"]
    assert (await api.delete(f"{LINKS}/{seen['links'][0]['id']}")).status_code == 204
    assert (await api.delete(f"{FILES}/{file}", headers=desk.seen(file))).status_code == 204


async def test_an_infected_file_is_told_to_its_sender_and_to_the_owners(desk: Desk, members_can: StandingRole) -> None:
    """هرکس یک بار: فرستنده تا فایل سالم بیاورد و مالک تا بداند. فایل سالم اعلان ندارد."""
    members_can({UPLOAD, READ})
    sender, bystander = (add_member(desk.db, desk.tenant, name) for name in ("sender", "bystander"))
    await desk.stored(PDF, "ok.pdf")
    for uploader, name in ((sender, "فاکتور.pdf"), (desk.tenant.owner, "own.pdf")):
        answer = await send(await desk.api(uploader), PDF + MALWARE, name)
        assert answer.status_code == 201, answer.text
    await desk.scan()
    sql = "SELECT * FROM core.notification WHERE tenant_id = %s AND template_code = 'core.attachment_infected'"
    told = rows(desk.db, sql, desk.tenant.id)
    owner = desk.tenant.owner.user_id
    assert {(n["recipient_user_id"], n["params"]["file"]) for n in told} == {
        (sender.user_id, "فاکتور.pdf"), (owner, "فاکتور.pdf"), (owner, "own.pdf"),
    }  # fmt: skip
    assert len(told) == 3
    assert bystander.user_id not in {n["recipient_user_id"] for n in told}
    assert {n["resource_type"] for n in told} == {"core.attachment"}


@pytest.mark.inv("INV-ATT-03")
async def test_the_same_link_twice_is_one_link(desk: Desk) -> None:
    owner, api = desk.tenant.owner, await desk.api()
    paper, file = PAPERS.new(owner), await desk.stored()
    answers = await asyncio.gather(*(api.post(f"{FILES}/{file}/links", json=body_for(paper)) for _ in range(5)))
    assert {a.status_code for a in answers} == {201}
    assert len({a.json()["id"] for a in answers}) == 1
    other_role = await api.post(f"{FILES}/{file}/links", json=body_for(paper, "invoice_image"))
    assert other_role.json()["id"] != answers[0].json()["id"]


async def test_a_link_needs_a_document_you_can_edit(desk: Desk, tenant_b: SeedTenant) -> None:
    owner, api = desk.tenant.owner, await desk.api()
    stranger = add_member(desk.db, desk.tenant, "دیگری")
    file = await desk.stored()
    hidden, final = PAPERS.new(stranger), PAPERS.new(owner)
    PAPERS.final.add(final.id)
    unknown = await api.post(f"{FILES}/{file}/links", json={"owner_type": "core.nothing", "owner_id": str(uuid4())})
    assert (unknown.status_code, unknown.json()["errors"][0]["pointer"]) == (422, "/owner_type")
    refused = await api.post(f"{FILES}/{file}/links", json=body_for(hidden))
    assert (refused.status_code, refused.json()["code"]) == (422, "core.reference.not_found")
    assert (await api.post(f"{FILES}/{file}/links", json=body_for(final))).status_code == 403
    ours = PAPERS.new(owner, tenant_b.owner)
    assert (await api.post(f"{FILES}/{file}/links", json=body_for(ours))).status_code == 201
    link = desk_link(desk, file)
    foreign = await desk.edge.client(tenant_b.owner)
    for answer in (
        await foreign.get(f"{FILES}/{file}"),
        await foreign.get(f"{FILES}/{file}/content"),
        await foreign.post(f"{FILES}/{file}/links", json=body_for(ours)),
        await foreign.delete(f"{LINKS}/{link}"),
        await foreign.delete(f"{FILES}/{file}", headers=desk.seen(file)),
    ):
        assert (answer.status_code, answer.json()["code"]) == (404, "core.resource.not_found")
    assert desk.row(file)["status"] == "clean"


async def test_a_link_needs_the_right_of_sending_files(desk: Desk, worker: Member, members_can: StandingRole) -> None:
    """دیدن فایل بس نیست: پیوندی که با سند قفل شود فایل دیگری را برای همیشه نگه می‌دارد."""
    company = desk.tenant.company_id
    owner_api, paper = await desk.api(), PAPERS.new(desk.tenant.owner, worker)
    file = await desk.stored()
    link = (await owner_api.post(f"{FILES}/{file}/links", json=body_for(paper))).json()["id"]
    members_can({READ})
    api = await desk.api(worker)
    for refused in (
        await api.post(f"{FILES}/{file}/links", json=body_for(PAPERS.new(worker))),
        await api.delete(f"{LINKS}/{link}"),
    ):
        assert (refused.status_code, refused.json()["code"]) == (403, "core.auth.forbidden")
    members_can.within({READ: None, UPLOAD: company})  # فایل سراسری است و فرستندهٔ یک شرکت آن را نگه نمی‌دارد
    refused = await api.post(f"{FILES}/{file}/links", json=body_for(PAPERS.new(worker)))
    assert (refused.status_code, refused.json()["code"]) == (403, "core.auth.forbidden")
    assert desk.count("attachment_link") == 1
    mine = (await send(api, PDF, params={"company_id": str(company)})).json()["id"]
    assert (await api.post(f"{FILES}/{mine}/links", json=body_for(PAPERS.new(worker)))).status_code == 201


async def test_a_repeated_link_command_is_one_command(desk: Desk) -> None:
    api, paper, file = await desk.api(), PAPERS.new(desk.tenant.owner), await desk.stored()
    key = {"Idempotency-Key": str(uuid4())}
    first, again = [await api.post(f"{FILES}/{file}/links", json=body_for(paper), headers=key) for _ in range(2)]
    assert (first.status_code, again.status_code, again.json()) == (201, 201, first.json())
    assert again.headers["Idempotent-Replayed"] == "true"
    gone = {"Idempotency-Key": str(uuid4())}
    removed = [await api.delete(f"{LINKS}/{first.json()['id']}", headers=gone) for _ in range(2)]
    assert [r.status_code for r in removed] == [204, 204]
    assert removed[1].headers["Idempotent-Replayed"] == "true"
    sql = (
        "SELECT action FROM core.audit_log WHERE tenant_id = %s AND action LIKE 'core.attachment.%%linked' ORDER BY seq"
    )
    assert [r["action"] for r in rows(desk.db, sql, desk.tenant.id)] == [
        "core.attachment.linked", "core.attachment.unlinked"
    ]  # fmt: skip


def desk_link(desk: Desk, file: UUID) -> UUID:
    [found] = rows(desk.db, "SELECT id FROM core.attachment_link WHERE attachment_id = %s", file)
    return UUID(str(found["id"]))


# ---------------------------------------------------------------- دیدن


async def test_who_sees_a_file(desk: Desk, worker: Member, members_can: StandingRole) -> None:
    """مجوز خواندن پیوست کلید همهٔ پیوست‌ها نیست: فرستنده، بینندهٔ سند و مدیر پیوست."""
    api, file = await desk.api(worker), await desk.stored()
    members_can({READ})
    assert (await api.get(f"{FILES}/{file}")).status_code == 404
    hidden, seen = PAPERS.new(desk.tenant.owner), PAPERS.new(desk.tenant.owner, worker)
    owner_api = await desk.api()
    await owner_api.post(f"{FILES}/{file}/links", json=body_for(hidden))
    assert (await api.get(f"{FILES}/{file}")).status_code == 404
    await owner_api.post(f"{FILES}/{file}/links", json=body_for(seen))
    shown = (await api.get(f"{FILES}/{file}")).json()
    assert [link["owner_id"] for link in shown["links"]] == [str(seen.id)]  # سند دیگر حتی نامش هم نمی‌آید
    members_can({UPLOAD})
    assert (await api.get(f"{FILES}/{file}")).status_code == 403
    members_can({READ, DELETE})
    alone = await desk.stored(PNG, "b.png")
    assert (await api.get(f"{FILES}/{alone}")).status_code == 200
    members_can({READ, UPLOAD})
    mine = (await send(api, CSV, "c.csv")).json()["id"]
    assert (await api.get(f"{FILES}/{mine}")).status_code == 200
    assert (await owner_api.get(f"{FILES}/{mine}")).status_code == 200
    away = add_member(desk.db, desk.tenant, "سومی")
    assert (await (await desk.api(away)).get(f"{FILES}/{mine}")).status_code == 404


# ---------------------------------------------------------------- حذف


async def test_deleting_destroys_the_key_and_the_object(desk: Desk) -> None:
    api, file = await desk.api(), await desk.stored()
    paper = PAPERS.new(desk.tenant.owner)
    await api.post(f"{FILES}/{file}/links", json=body_for(paper))
    path = desk.object_of(file)
    backup = path.read_bytes()
    shown = await api.get(f"{FILES}/{file}")
    seen = {"If-Match": shown.headers["etag"]}
    assert (seen, shown.json()["row_version"]) == (desk.seen(file), desk.row(file)["row_version"])
    unread = await api.delete(f"{FILES}/{file}")
    assert (unread.status_code, unread.json()["code"]) == (428, "core.concurrency.precondition_required")
    old = await api.delete(f"{FILES}/{file}", headers={"If-Match": '"1"'})
    assert (old.status_code, old.json()["code"]) == (412, "core.concurrency.stale")
    key = {"Idempotency-Key": str(uuid4())} | seen
    assert (await api.delete(f"{FILES}/{file}", headers=key)).status_code == 204
    assert (await api.delete(f"{FILES}/{file}", headers=key)).status_code == 204  # تکرار همان درخواست
    assert (await api.delete(f"{FILES}/{file}", headers=seen)).status_code == 404
    assert (await api.get(f"{FILES}/{file}")).status_code == 404
    assert not path.exists()
    row = desk.row(file)
    assert (row["status"], row["encryption_key_ref"]) == ("deleted", "destroyed")
    assert row["deleted_at"] is not None
    assert desk.count("attachment_link") == 0
    path.write_bytes(backup)  # نسخهٔ پشتیبان شیء هم دیگر خوانده نمی‌شود
    with desk.db.admin() as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute("UPDATE core.attachment SET status = 'clean', deleted_at = NULL WHERE id = %s", (file,))
    opened = await api.get(f"{FILES}/{file}/content")
    assert opened.status_code == 500
    assert b"%PDF" not in opened.content


async def test_deleting_needs_its_own_permission(desk: Desk, worker: Member, members_can: StandingRole) -> None:
    members_can({READ, UPLOAD})
    api = await desk.api(worker)
    mine = (await send(api, PDF)).json()["id"]
    refused = await api.delete(f"{FILES}/{mine}", headers=desk.seen(mine))
    assert (refused.status_code, refused.json()["code"]) == (403, "core.auth.forbidden")
    assert desk.row(mine)["status"] == "uploaded"


@pytest.mark.inv("INV-ATT-03")
async def test_a_file_leaves_only_documents_that_the_deleter_may_edit(
    desk: Desk, worker: Member, members_can: StandingRole
) -> None:
    """حذف فایل، جدا کردنش از همهٔ سندهای آن است. سندی که کاربر ویرایش نمی‌کند (منتظر تأیید، یا مال دیگری) فایلش را نگه
    می‌دارد."""
    members_can({READ, UPLOAD, DELETE})
    owner, api = desk.tenant.owner, await desk.api()
    waiting, theirs, open_one = PAPERS.new(owner), PAPERS.new(owner), PAPERS.new(owner)
    file = await desk.stored()
    for paper in (waiting, open_one):
        assert (await api.post(f"{FILES}/{file}/links", json=body_for(paper))).status_code == 201
    PAPERS.final.add(waiting.id)  # هنوز قفل نشده است
    kept = await api.delete(f"{FILES}/{file}", headers=desk.seen(file))
    assert (kept.status_code, kept.json()["code"]) == (403, "core.auth.forbidden")
    PAPERS.final.discard(waiting.id)
    assert (await api.delete(f"{FILES}/{file}", headers=desk.seen(file))).status_code == 204

    other = await desk.stored()
    assert (await api.post(f"{FILES}/{other}/links", json=body_for(theirs))).status_code == 201
    colleague = await desk.api(worker)
    kept = await colleague.delete(f"{FILES}/{other}", headers=desk.seen(other))
    assert (kept.status_code, kept.json()["code"]) == (403, "core.auth.forbidden")
    assert desk.object_of(other).exists()
    assert desk.count("attachment_link") == 1


@pytest.mark.inv("INV-ATT-03")
async def test_a_lock_and_a_delete_at_the_same_time(desk: Desk) -> None:
    """یکی برنده است: یا فایل رفته و سند پیوندی ندارد، یا پیوند قفل است و فایل مانده؛ هرگز سند قطعی بی فایل."""
    owner = desk.tenant.owner
    for _ in range(6):
        paper, file = PAPERS.new(owner), await desk.stored()
        async with unit_of_work(ctx_for(owner), TxMode.WRITE) as uow:
            await SERVICE.attach(uow, file, AttachmentLinkIn(owner_type=paper.type, owner_id=paper.id))

        async def lock(paper: OwnerRef = paper) -> int:
            async with unit_of_work(ctx_for(owner), TxMode.WRITE) as uow:
                return await SERVICE.lock_links(uow, paper)

        async def remove(file: UUID = file) -> bool:
            try:
                async with unit_of_work(ctx_for(owner), TxMode.WRITE) as uow:
                    await SERVICE.delete(uow, file, desk.row(file)["row_version"])
            except ProblemError:
                return False
            return True

        locked, removed = await asyncio.gather(lock(), remove())
        assert (locked, removed) in {(1, False), (0, True)}
        assert desk.object_of(file).exists() is not removed


@pytest.mark.inv("INV-ATT-03")
async def test_no_file_joins_a_document_that_became_final(desk: Desk) -> None:
    """پیوستن و قطعی کردن هم‌زمان: پیوند یا پیش از قطعی شدن است و قفل می‌شود، یا رد می‌شود؛ هرگز پیوند بازِ سند قطعی."""
    owner = desk.tenant.owner
    paper, file = PAPERS.new(owner), await desk.stored()
    asked, go = asyncio.Event(), asyncio.Event()

    async def attach() -> bool:
        async with unit_of_work(ctx_for(owner), TxMode.WRITE) as uow:
            await SERVICE.attach(uow, file, AttachmentLinkIn(owner_type=paper.type, owner_id=paper.id))
            return True

    async def finalise() -> int:
        async with unit_of_work(ctx_for(owner), TxMode.WRITE) as uow:
            locked = await SERVICE.lock_links(uow, paper)
            PAPERS.final.add(paper.id)
            return locked

    # پیوستن میان سنجش سند و نوشتن پیوند می‌ایستد و قطعی کردن همان لحظه می‌رسد
    async def slow(uow: UnitOfWork, owner_id: UUID, action: str) -> bool:
        allowed = await PAPERS.allows(uow, owner_id, action)
        asked.set()
        await go.wait()
        return allowed

    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(attachments._OWNERS, paper.type, SimpleNamespace(allows=slow))
        joining = asyncio.create_task(attach())
        await asked.wait()
        ending = asyncio.create_task(finalise())
        await asyncio.wait({ending}, timeout=0.5)
        go.set()
        assert (await joining, await ending) == (True, 1)
    [link] = rows(desk.db, "SELECT is_locked FROM core.attachment_link WHERE attachment_id = %s", file)
    assert link["is_locked"] is True
    with pytest.raises(ProblemError, match=r"core\.auth\.forbidden"):  # سند دیگر قطعی است
        async with unit_of_work(ctx_for(owner), TxMode.WRITE) as uow:
            await SERVICE.attach(uow, file, AttachmentLinkIn(owner_type=paper.type, owner_id=paper.id, role="late"))


# ---------------------------------------------------------------- نگهداری


async def test_the_daily_sweep_takes_only_what_has_no_row(desk: Desk) -> None:
    kept = desk.object_of(await desk.stored())
    folder, day_ago = kept.parent, time.time() - 25 * 3600
    old, young, other = folder / str(uuid4()), folder / str(uuid4()), folder / "notes.txt"
    for path in (old, young, other):
        path.write_bytes(b"x")
    for path in (kept, old, other):
        os.utime(path, (day_ago, day_ago))
    removed = await desk.stored(PNG, "b.png")
    ghost = desk.object_of(removed)
    copy = ghost.read_bytes()
    assert (await (await desk.api()).delete(f"{FILES}/{removed}", headers=desk.seen(removed))).status_code == 204
    ghost.write_bytes(copy)  # پاک کردن پس از COMMIT شکست خورده بود
    waiting = await desk.stored(CSV, "c.csv", scan=False)
    desk.scanner.up = False
    await desk.scan()
    assert desk.row(waiting)["status"] == "scan_failed"
    desk.scanner.up = True
    with desk.db.admin() as conn:
        conn.execute("SET session_replication_role = replica")
        conn.execute("UPDATE core.attachment SET updated_at = now() - interval '2 hours' WHERE id = %s", (waiting,))
    async with unit_of_work(ctx_for(desk.tenant.owner), TxMode.WRITE) as uow:
        await JobQueue().enqueue(uow, ATTACHMENT_CLEANUP, CleanupIn())
    await desk.scan()
    assert [path.exists() for path in (kept, old, young, other, ghost)] == [True, False, True, True, False]
    assert desk.row(waiting)["status"] == "clean"  # با راه افتادن اسکنر خودبه‌خود بررسی شد


async def test_a_large_file_passes_in_pieces(desk: Desk) -> None:
    """نه در بارگذاری و نه در دانلود فایل یک‌جا در حافظهٔ برنامه نمی‌آید."""
    limit(desk.db, desk.tenant, 1 << 28)
    size, piece = 96 << 20, bytes(1 << 18)

    async def body() -> AsyncIterator[bytes]:
        yield PDF.ljust(1 << 18, b" ")
        for _ in range(size // len(piece) - 1):
            yield piece

    async with unit_of_work(ctx_for(desk.tenant.owner), TxMode.WRITE) as uow:
        tracemalloc.start()
        try:
            file = await SERVICE.upload(uow, stream=body(), file_name="big.pdf")
            _, uploaded = tracemalloc.get_traced_memory()
            tracemalloc.reset_peak()
            await uow.session.execute(text("SELECT 1"))
        finally:
            tracemalloc.stop()
    assert file.size_bytes == size
    assert uploaded < 24 << 20, uploaded
    await desk.scan()
    async with unit_of_work(ctx_for(desk.tenant.owner), TxMode.READ) as uow:
        ticket = await SERVICE.open(uow, file.id)
    tracemalloc.start()
    try:
        total = sum([len(chunk) async for chunk in SERVICE.content(ticket)])
        _, downloaded = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert total == size
    assert downloaded < 24 << 20, downloaded


def test_a_link_names_a_real_kind_of_document() -> None:
    for wrong in ("journal", "ledger.", "Ledger.Entry", "a.b.c", "../x.y"):
        with pytest.raises(ValueError, match="owner_type"):
            AttachmentLinkIn.model_validate({"owner_type": wrong, "owner_id": str(uuid4())})
    assert AttachmentLinkIn(owner_type="core.x", owner_id=uuid4()).role == "attachment"
