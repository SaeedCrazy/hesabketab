"""فایل‌های نمونه، اسکنر ساختگی و میز کار پیوست: برنامهٔ واقعی، دیسک واقعی، کلید واقعی و کارگر واقعی."""

from __future__ import annotations

import io
import zipfile
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.notifications import serving_with, using_services
from tests.support.runtime import Bench, bench, rows
from tests.support.tenants import Member, SeedTenant

from hesabketab.core.api.attachments import OwnerRef, ScannerUnavailableError, ScanVerdict, register_attachment_owner
from hesabketab.core.jobs.attachments import ATTACHMENT_CLEANUP, ATTACHMENT_SCAN
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.security.local_keys import create_master_key
from hesabketab.kernel.settings import KmsSettings, ObjectStoreSettings, Settings

MALWARE = b"HK-TEST-MALWARE"  # امضای خود آزمون؛ رشتهٔ معروف EICAR ضدویروس رایانهٔ توسعه‌دهنده را بیدار می‌کند
PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF\n"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + bytes(17)
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + bytes(20) + b"\xff\xd9"
CSV = "کد,نام\n1,پیراهن\n".encode()
HTML = b"<!doctype html><script>fetch('/api/v1/me')</script>"
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(504)  # آغاز همهٔ فایل‌های قدیمی آفیس و نصب‌کنندهٔ ویندوز
SVG = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>'
FILES = "/api/v1/core/attachments"
LINKS = "/api/v1/core/attachment-links"
READ, UPLOAD, DELETE = "core.attachment.read", "core.attachment.upload", "core.attachment.delete"
_CONTENT_TYPES = b'<?xml version="1.0"?><Types/>'


def workbook(**changes: bytes | None) -> bytes:
    """کارپوشهٔ اکسل کوچک. `changes`: محتوای مدخل‌های بیشتر؛ None یعنی این مدخل نباشد."""
    entries: dict[str, bytes | None] = {
        "[Content_Types].xml": _CONTENT_TYPES,
        "xl/workbook.xml": b"<workbook/>",
        "xl/worksheets/sheet1.xml": b"<worksheet/>",
    }
    return archive({name: body for name, body in (entries | changes).items() if body is not None})


def archive(entries: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for name, body in entries.items():
            target.writestr(name, body)
    return out.getvalue()


class FakeScanner:
    """جای ClamAV: محتوا را تا پایان می‌خواند و فقط `MALWARE` را می‌شناسد."""

    def __init__(self) -> None:
        self.up = True
        self.breaks = False
        self.reads_all = True
        self.seen = 0

    async def scan(self, content: AsyncIterator[bytes]) -> ScanVerdict:
        if not self.up:
            raise ScannerUnavailableError("the scanner is down")
        if self.breaks:
            raise ValueError("a fault nobody expected")
        tail = b""
        async for chunk in content:
            self.seen += len(chunk)
            if MALWARE in tail + chunk:
                return ScanVerdict("infected", "fake", "42", "Test.Malware")
            tail = chunk[-len(MALWARE) :]
            if not self.reads_all:
                break
        return ScanVerdict("clean", "fake", "42")


@dataclass
class Papers:
    """سند ساختگی یک ماژول: چه کسی آن را می‌بیند و آیا هنوز پیش‌نویس است."""

    readers: dict[UUID, set[UUID]] = field(default_factory=dict)
    final: set[UUID] = field(default_factory=set)

    def new(self, *readers: Member) -> OwnerRef:
        paper = uuid4()
        self.readers[paper] = {m.user_id for m in readers}
        return OwnerRef(PAPER, paper)

    async def allows(self, uow: UnitOfWork, owner_id: UUID, action: str) -> bool:
        visible = uow.ctx.principal.user_id in self.readers.get(owner_id, ())
        return visible and (action == "read" or owner_id not in self.final)


PAPER = "core.test_paper"
PAPERS = Papers()
register_attachment_owner(PAPER, PAPERS)


@dataclass
class Desk:
    edge: EdgeUnderTest
    db: Database
    tenant: SeedTenant
    files: Path
    worker: Bench
    scanner: FakeScanner
    settings: Settings

    async def api(self, member: Member | None = None) -> httpx.AsyncClient:
        return await self.edge.client(member or self.tenant.owner)

    async def scan(self) -> None:
        await self.worker.work()

    async def stored(self, body: bytes = PDF, name: str = "a.pdf", *, scan: bool = True, **options: Any) -> UUID:
        """فایلی که مالک فرستاده و اسکنش تمام شده است."""
        answer = await send(await self.api(), body, name, **options)
        assert answer.status_code == 201, answer.text
        if scan:
            await self.scan()
        return UUID(answer.json()["id"])

    def row(self, attachment_id: UUID | str) -> dict[str, Any]:
        [found] = rows(self.db, "SELECT * FROM core.attachment WHERE id = %s", attachment_id)
        return found

    def seen(self, attachment_id: UUID | str) -> dict[str, str]:
        """سرآیند کسی که همین نسخهٔ پیوست را خوانده است."""
        return {"If-Match": f'"{self.row(attachment_id)["row_version"]}"'}

    def count(self, table: str) -> int:
        sql = f"SELECT count(*) AS n FROM core.{table} WHERE tenant_id = %s"
        return int(rows(self.db, sql, self.tenant.id)[0]["n"])

    def objects(self) -> list[Path]:
        base = self.files / "t" / str(self.tenant.id)
        return sorted(p for p in base.rglob("*") if p.is_file())

    def object_of(self, attachment_id: UUID | str) -> Path:
        return self.files / str(self.row(attachment_id)["object_key"])


async def send(
    api: httpx.AsyncClient, body: Any, name: str = "a.pdf", *, type_: str | None = None, **options: Any
) -> httpx.Response:
    headers = {"X-HK-File-Name": quote(name, safe=""), **options.pop("headers", {})}
    if type_ is not None:
        headers["Content-Type"] = type_
    return await api.post(FILES, content=body, headers=headers, **options)


def file_settings(settings: Settings, folder: Path) -> Settings:
    """دیسک و کلید اصلی همین آزمون."""
    master = folder / "master.key"
    create_master_key(master)
    return settings.model_copy(
        update={
            "kms": KmsSettings(kind="local", master_key_file=master),
            "object_store": ObjectStoreSettings(kind="fs", fs_root=folder / "objects"),
        }
    )


@asynccontextmanager
async def desk_for(
    settings: Settings, db: Database, router: DbRouter, tenant: SeedTenant, folder: Path
) -> AsyncIterator[Desk]:
    settings, scanner = file_settings(settings, folder), FakeScanner()
    async with serving(settings) as edge:
        with using_services(serving_with(settings, scanner=scanner)):
            worker = bench(db, router, ATTACHMENT_SCAN, ATTACHMENT_CLEANUP)
            yield Desk(edge, db, tenant, folder / "objects", worker, scanner, settings)


def pieces(body: bytes, size: int) -> Iterator[bytes]:
    for start in range(0, len(body), size):
        yield body[start : start + size]


async def once(body: bytes) -> AsyncIterator[bytes]:
    yield body
