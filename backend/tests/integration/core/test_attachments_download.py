"""دانلود پیوست: فقط محتوای سالم و همیشه به شکل فایل (INV-ATT-04)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from urllib.parse import unquote

import pytest
from tests.support.attachments import CSV, FILES, MALWARE, PDF, READ, UPLOAD, Desk, desk_for, send, workbook
from tests.support.authz import StandingRole
from tests.support.database import Database
from tests.support.runtime import rows
from tests.support.settings import scoped, store
from tests.support.tenants import Member, SeedTenant, open_support_session

from hesabketab.core.api.settings import Level, SettingScope
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db


@pytest.fixture
async def desk(
    app_settings: Settings, db: Database, db_router: DbRouter, tenant_a: SeedTenant, tmp_path: Path
) -> AsyncIterator[Desk]:
    async with desk_for(app_settings, db, db_router, tenant_a, tmp_path) as ready:
        yield ready


@pytest.mark.inv("INV-ATT-04")
async def test_download_requires_clean(desk: Desk) -> None:
    api = await desk.api()
    file = await desk.stored(scan=False)
    early = await api.get(f"{FILES}/{file}/content")
    assert (early.status_code, early.json()["code"]) == (409, "core.attachment.not_ready")
    desk.scanner.up = False
    await desk.scan()
    failed = await api.get(f"{FILES}/{file}/content")
    assert (failed.status_code, failed.json()["code"]) == (409, "core.attachment.not_ready")
    with scoped(desk.db, desk.tenant.id) as conn:
        store(conn, desk.tenant.id, "core.attachment.allow_unscanned", SettingScope(Level.TENANT), value=True)
    accepted = await api.get(f"{FILES}/{file}/content")
    assert (accepted.status_code, accepted.content) == (200, PDF)
    desk.scanner.up = True
    bad = await desk.stored(PDF + MALWARE)
    refused = await api.get(f"{FILES}/{bad}/content")  # پذیرفتن فایل بررسی‌نشده راه فایل آلوده نیست
    assert (refused.status_code, refused.json()["code"]) == (409, "core.attachment.infected")


@pytest.mark.inv("INV-ATT-04")
@pytest.mark.parametrize("mode", ["read_only", "read_write"])
async def test_support_never_takes_a_file_out(desk: Desk, mode: str, real_authorizer: None) -> None:
    """تصمیم مالک D4-2: پشتیبان نام و وضعیت فایل را می‌بیند تا کمک کند، ولی محتوای آن را نه."""
    file, owner = await desk.stored(), desk.tenant.owner
    session = open_support_session(desk.db, desk.tenant, mode, target=owner.user_id)
    support = await desk.edge.client(owner, impersonation=session)
    assert (await support.get(f"{FILES}/{file}")).json()["status"] == "clean"
    refused = await support.get(f"{FILES}/{file}/content")
    assert (refused.status_code, refused.json()["code"]) == (403, "core.impersonation.export_forbidden")
    [denied] = rows(
        desk.db,
        "SELECT act_staff_id, outcome, resource_id FROM core.audit_log"
        " WHERE tenant_id = %s AND action = 'core.attachment.download'",
        desk.tenant.id,
    )
    assert denied == {"act_staff_id": session.staff_id, "outcome": "denied", "resource_id": file}


@pytest.mark.inv("INV-ATT-04")
@pytest.mark.parametrize("size", [0, 1, 262_143, 262_144, 262_145, 1_000_003])
async def test_the_file_comes_back_byte_for_byte_and_as_a_download(desk: Desk, size: int) -> None:
    body = PDF + bytes(n % 251 for n in range(size))
    file = await desk.stored(body, "گزارش «ماه».pdf")
    answer = await (await desk.api()).get(f"{FILES}/{file}/content")
    assert (answer.status_code, answer.content == body) == (200, True)
    headers = answer.headers
    assert headers["content-disposition"].startswith("attachment; filename=\"file.pdf\"; filename*=UTF-8''")
    assert unquote(headers["content-disposition"].rpartition("''")[2]) == "گزارش «ماه».pdf"
    assert headers["content-type"] == "application/pdf"
    assert headers["content-length"] == str(len(body))
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["cache-control"] == "private, no-store"
    assert "sandbox" in headers["content-security-policy"]


@pytest.mark.parametrize("range_", ["bytes=0-9", "bytes=-1", "bytes=0-0,5-9", "bytes=9999999-", "x"])
async def test_a_range_is_answered_with_the_whole_file(desk: Desk, range_: str) -> None:
    file = await desk.stored()
    answer = await (await desk.api()).get(f"{FILES}/{file}/content", headers={"Range": range_, "If-Range": '"x"'})
    assert (answer.status_code, answer.content) == (200, PDF)
    assert answer.headers["accept-ranges"] == "none"
    assert "content-range" not in answer.headers


@pytest.mark.parametrize(
    ("body", "name", "type_"),
    [
        (CSV, "=cmd.csv", "text/csv; charset=utf-8"),
        (workbook(), 'a"\r\nX-Evil: 1.xlsx', "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ],
    ids=["csv", "xlsx"],
)
async def test_no_header_is_made_from_a_name(desk: Desk, body: bytes, name: str, type_: str) -> None:
    file = await desk.stored(body, name)
    answer = await (await desk.api()).get(f"{FILES}/{file}/content")
    assert (answer.status_code, answer.content) == (200, body)
    assert answer.headers["content-type"] == type_
    assert "x-evil" not in answer.headers
    disposition = answer.headers["content-disposition"]
    assert disposition.count('"') == 2
    assert disposition.isascii()


@pytest.mark.parametrize("damage", ["gone", "first", "cut", "swapped"])
async def test_a_damaged_object_is_never_a_good_answer(desk: Desk, damage: str) -> None:
    """شیء گم‌شده یا دست‌خورده پیش از سرآیند پاسخ دیده می‌شود، یا اتصال می‌شکند؛ هرگز محتوای دیگری نمی‌رسد."""
    file, other = await desk.stored(PDF + bytes(600_000)), await desk.stored(PDF + b"1" * 600_000)
    path = desk.object_of(file)
    sealed = bytearray(path.read_bytes())
    if damage == "gone":
        path.unlink()
    elif damage == "first":
        sealed[100] ^= 1
        path.write_bytes(sealed)
    elif damage == "swapped":
        path.write_bytes(desk.object_of(other).read_bytes())
    else:
        path.write_bytes(sealed[: len(sealed) // 2])
    answer = await (await desk.api()).get(f"{FILES}/{file}/content")
    assert answer.content != PDF + bytes(600_000)
    if damage == "cut":
        assert len(answer.content) < 600_000
        return
    assert answer.status_code == 500
    assert answer.headers["content-type"].startswith("application/problem+json")


async def test_reading_needs_the_right_of_reading(desk: Desk, worker: Member, members_can: StandingRole) -> None:
    members_can({UPLOAD, READ})
    api = await desk.api(worker)
    file = (await send(api, PDF)).json()["id"]
    await desk.scan()
    assert (await api.get(f"{FILES}/{file}/content")).content == PDF
    members_can({UPLOAD})
    refused = await api.get(f"{FILES}/{file}/content")
    assert (refused.status_code, refused.json()["code"]) == (403, "core.auth.forbidden")
    nobody = await desk.edge.anonymous(desk.tenant.ref)
    assert (await nobody.get(f"{FILES}/{file}/content")).status_code == 401
