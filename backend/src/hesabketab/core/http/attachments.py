"""مسیرهای پیوست (۰۲ §۶). بدنهٔ بارگذاری خود فایل است، نه فرم چندبخشی؛ نامش در سرآیند می‌آید تا در لاگ نشانی نماند."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated
from urllib.parse import quote, unquote
from uuid import UUID

import structlog
from fastapi import APIRouter, Depends, Header, Query, Request, status
from fastapi.responses import StreamingResponse

from hesabketab.core.api.attachments import (
    HARD_LIMIT,
    AttachmentLinkIn,
    AttachmentLinkOut,
    AttachmentOut,
    AttachmentService,
    DownloadTicket,
)
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.route import Uow, hk_route
from hesabketab.kernel.http.state import request_context

__all__ = ["router"]

router = APIRouter(tags=["core"])
_service = AttachmentService()
log = structlog.get_logger(__name__)
READ, UPLOAD, DELETE = "core.attachment.read", "core.attachment.upload", "core.attachment.delete"
FILE_NAME = "X-HK-File-Name"

CompanyId = Annotated[UUID | None, Query(description="Company of the file. Empty: the whole business.")]


def _file_name(
    value: Annotated[
        str,
        Header(
            alias=FILE_NAME,
            max_length=3000,
            description="File name, percent-encoded UTF-8 (`encodeURIComponent`).",
        ),
    ],
) -> str:
    try:
        return unquote(value, errors="strict")
    except UnicodeDecodeError:
        wrong = FieldError(pointer=f"/header/{FILE_NAME}", code=ErrorCode.VALIDATION_FAILED)
        raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[wrong]) from None


async def _fits(request: Request, company_id: CompanyId = None) -> None:
    """سقف کسب‌وکار پیش از خواندن نخستین بایت سنجیده می‌شود. اندازهٔ دروغ را خود سرور HTTP نمی‌پذیرد و هنگام نوشتن هم
    دوباره شمرده می‌شود."""
    declared = request.headers.get("content-length")
    if declared is None or not declared.isascii() or not declared.isdecimal():
        raise ProblemError(ErrorCode.ATTACHMENT_LENGTH_REQUIRED)
    async with unit_of_work(request_context(request), TxMode.READ) as uow:
        await current_authorizer().require(uow, UPLOAD, ScopeRef(company_id=company_id))
        limit = await _service.size_limit(uow, company_id)
    if int(declared) > limit:
        raise ProblemError(ErrorCode.REQUEST_TOO_LARGE)


@router.post("/core/attachments", operation_id="core_attachment_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission=UPLOAD, tx=TxMode.WRITE, raw_body=HARD_LIMIT)
async def upload(
    uow: Uow,
    request: Request,
    checked: Annotated[None, Depends(_fits)],
    file_name: Annotated[str, Depends(_file_name)],
    company_id: CompanyId = None,
) -> AttachmentOut:
    """Upload one file: the body is the file itself.

    PDF, images, `.xlsx` without macros and CSV are accepted, by content and not by name; the old `.xls` format is not.
    The file can be downloaded after its malware scan (`status`)."""
    await current_authorizer().require(uow, UPLOAD, ScopeRef(company_id=company_id))
    return await _service.upload(
        uow,
        stream=request.stream(),
        file_name=file_name,
        declared_type=request.headers.get("content-type"),
        company_id=company_id,
    )


@router.get("/core/attachments/{id}", operation_id="core_attachment_get")
@hk_route(permission=READ, tx=TxMode.READ)
async def get_attachment(uow: Uow, id: UUID) -> AttachmentOut:
    """One file and its scan result. You see your own uploads and the files of documents you can open."""
    return await _service.get(uow, id)


@router.get(
    "/core/attachments/{id}/content",
    operation_id="core_attachment_download",
    response_class=StreamingResponse,
    responses={200: {"content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}}}},
)
@hk_route(permission=READ, tx=TxMode.READ)
async def download(request: Request, id: UUID) -> StreamingResponse:
    """The file, always as a download and never shown inside this site. Byte ranges are not supported. A support session
    gets no file."""
    async with unit_of_work(request_context(request), TxMode.READ) as uow:
        ticket = await _service.open(uow, id)
    # تراکنش بسته است؛ دانلود کند هیچ اتصالی نگه نمی‌دارد. تکهٔ اول پیش از پاسخ خوانده می‌شود تا شیء گم‌شده یا
    # دست‌خورده خطا باشد، نه یک فایل خالیِ موفق.
    content = _service.content(ticket)
    first = await anext(content)
    return StreamingResponse(_rest(first, content), media_type=ticket.content_type, headers=_headers(ticket))


async def _rest(first: bytes, content: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    yield first
    async for chunk in content:
        yield chunk


def _headers(ticket: DownloadTicket) -> dict[str, str]:
    """نام یونیکد طبق RFC 6266؛ نام سادهٔ ASCII فقط برای کلاینت‌های قدیمی است و هیچ نویسه‌ای از نام واقعی در آن نمی‌آید
    که بتواند از گیومه بیرون بزند."""
    plain, encoded = f"file.{ticket.file_name.rpartition('.')[2].lower()}", quote(ticket.file_name, safe="")
    return {
        "Content-Disposition": f"attachment; filename=\"{plain}\"; filename*=UTF-8''{encoded}",
        "Content-Length": str(ticket.size),
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Cache-Control": "private, no-store",
        "Accept-Ranges": "none",
    }


@router.post(
    "/core/attachments/{id}/links", operation_id="core_attachment_link_create", status_code=status.HTTP_201_CREATED
)
@hk_route(permission=UPLOAD, tx=TxMode.WRITE)
async def link(uow: Uow, id: UUID, body: AttachmentLinkIn) -> AttachmentLinkOut:
    """Attach a file to a document you can edit. The same link twice is one link."""
    return await _service.attach(uow, id, body)


@router.delete(
    "/core/attachment-links/{id}", operation_id="core_attachment_link_delete", status_code=status.HTTP_204_NO_CONTENT
)
@hk_route(permission=UPLOAD, tx=TxMode.WRITE)
async def unlink(uow: Uow, id: UUID) -> None:
    """Take a file off a document. Not possible once the document is final."""
    await _service.detach(uow, id)


@router.delete("/core/attachments/{id}", operation_id="core_attachment_delete", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission=DELETE, tx=TxMode.WRITE)
async def delete(uow: Uow, id: UUID, expected_version: IfMatch) -> None:
    """Delete a file for good. A file of a final document cannot be deleted."""
    await _service.delete(uow, id, expected_version)
