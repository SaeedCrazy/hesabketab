"""تأیید سند دستی (INV-LED-09؛ ۰۲ §۵-۵).

اگر کسب‌وکار برای `ledger.journal` سیاست تأیید دارد، سند دستی فقط با تأیید همان محتوا ثبت می‌شود. «محتوا» سند حل‌شده است،
یعنی همان سطرهایی که در دفتر می‌نشیند با نرخ و مبلغ پایه‌شان، و فایل‌های پیوست؛ پس نرخ روز تازه یا مدرکی که پس از درخواست
پاک شده هم تأیید پیشین را باطل می‌کند. دروازه در خود موتور ثبت صدا زده می‌شود، پس صفحه، کلید API، فایل ورودی و رونوشت همه
از همین یک راه می‌گذرند.
"""

from __future__ import annotations

from collections.abc import Collection
from uuid import UUID

from sqlalchemy import RowMapping, select

from hesabketab.core.api import (
    ApiKeyService,
    ApprovalRequestOut,
    ApprovalService,
    ApprovalSubject,
    AttachmentService,
    OwnerRef,
    content_fingerprint,
)
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.time.jalali import to_jalali
from hesabketab.ledger.api.access import audited
from hesabketab.ledger.api.posting import DOC_TYPE, PreparedVoucher
from hesabketab.ledger.infra.drafts import DraftRepository

__all__ = ["JournalApproval"]


type Files = tuple[tuple[str, str], ...]  # (شناسهٔ پیوست، درهم محتوا)


def subject_of(voucher: PreparedVoucher, draft: RowMapping, files: Files) -> ApprovalSubject:
    """آنچه تأییدکننده به آن رأی می‌دهد. هر چیزی که در دفتر اثر دارد در اثرانگشت هست، و مدارک پیوست هم.

    `created_by` سازندهٔ پیش‌نویس است؛ اگر حساب سرویس باشد، پایگاه داده سازندهٔ کلیدش را هم از تصمیم کنار می‌گذارد. کسانی
    که بعداً ویرایش کرده‌اند در `JournalApproval.on_decided` سنجیده می‌شوند.
    """
    request = voucher.request
    content = {
        "company_id": request.company_id,
        "branch_id": request.branch_id,
        "date": request.journal_date,
        "type": voucher.kind["code"],
        "description": request.description,
        "currency": voucher.day.base_currency,
        "lines": [
            {
                "account_id": line.account_id,
                "branch_id": line.branch_id,
                "dimensions": line.dims,
                "side": line.side,
                "kind": line.kind,
                "currency": line.currency,
                "rate": line.rate,
                "amount": line.txn,
                "amount_base": line.base,
                "quantity": line.quantity,
                "description": line.description,
            }
            for line in voucher.lines
        ],
        "files": files,
    }
    title = f"{to_jalali(request.journal_date).isoformat()} {request.description}".strip()
    return ApprovalSubject(
        subject_type=DOC_TYPE,
        subject_id=draft["id"],
        subject_ref=title[:200],
        company_id=request.company_id,
        fingerprint=content_fingerprint(content),
        amount_base=voucher.total.debit,
        currency=voucher.day.base_currency,
        created_by=draft["created_by"],
    )


class DraftApproval:
    """`VoucherApproval` یک پیش‌نویس قفل‌شده.

    تأیید باید همان درخواستی باشد که پیش‌نویس در دست دارد: ویرایش، حتی اگر به متن پیشین برگردد، تأیید تازه می‌خواهد.
    """

    def __init__(self, draft: RowMapping) -> None:
        self._draft = draft
        self._approvals = ApprovalService()
        self._attachments = AttachmentService()
        self._asked: tuple[PreparedVoucher, UUID | None] | None = None
        self._files: Files = ()

    async def approved(self, uow: UnitOfWork, voucher: PreparedVoucher) -> UUID | None:
        if self._asked is None or self._asked[0] is not voucher:
            self._asked = (voucher, await self._ask(uow, voucher))
        return self._asked[1]

    async def missing(self, uow: UnitOfWork, voucher: PreparedVoucher) -> bool:
        """آیا این سند پیش از ثبت تأیید (تازه) می‌خواهد؟"""
        try:
            async with uow.savepoint():
                await self.approved(uow, voucher)
        except ProblemError as exc:
            if exc.code is not ErrorCode.APPROVAL_REQUIRED:
                raise
            return True
        return False

    async def request(self, uow: UnitOfWork, voucher: PreparedVoucher) -> UUID:
        return await self._approvals.request(uow, await self._subject(uow, voucher))

    async def confirm_files(self, uow: UnitOfWork) -> None:
        """پس از قفل شدن پیوست‌ها: مدارک همان‌هایی است که تأیید شده بود. صاحب مجوز حذف فایل پشت قفل پیش‌نویس نمی‌ماند."""
        if self._asked is not None and self._asked[1] is not None and await self._files_now(uow) != self._files:
            raise ProblemError(ErrorCode.CONCURRENCY_CONFLICT)

    async def _subject(self, uow: UnitOfWork, voucher: PreparedVoucher) -> ApprovalSubject:
        self._files = await self._files_now(uow)
        return subject_of(voucher, self._draft, self._files)

    async def _files_now(self, uow: UnitOfWork) -> Files:
        owner = OwnerRef(DOC_TYPE, self._draft["id"])
        found = await self._attachments.of_owners(uow, [owner])
        return tuple(sorted((str(file.id), file.sha256) for file in found[owner]))

    async def _ask(self, uow: UnitOfWork, voucher: PreparedVoucher) -> UUID | None:
        subject = await self._subject(uow, voucher)
        if await self._approvals.requirement(uow, subject) is None:
            return None
        if self._draft["status"] != "approved":
            raise ProblemError(ErrorCode.APPROVAL_REQUIRED)
        request_id = await self._approvals.require_approved(uow, subject)
        if request_id != self._draft["approval_request_id"]:
            raise ProblemError(ErrorCode.APPROVAL_REQUIRED)
        return request_id


class JournalApproval:
    """گیرندهٔ نتیجهٔ تأیید سند دستی.

    تأیید سند را ثبت نمی‌کند: کسی که مجوز ثبت دارد دوباره می‌فرستد. پس نه تأییدکننده مجوز ثبت می‌خواهد و نه سندی در نبود
    حسابدار با تاریخ و نرخ کهنه در دفتر می‌نشیند. خبر نتیجه را `core` به درخواست‌دهنده می‌دهد.
    """

    subject_type = DOC_TYPE

    def __init__(self) -> None:
        self._drafts = DraftRepository()

    async def on_decided(self, uow: UnitOfWork, request: ApprovalRequestOut) -> None:
        draft = await self._drafts.get(uow, request.subject_id, lock=True)
        if draft is None or draft["approval_request_id"] != request.id:
            return  # درخواست کهنهٔ پیش‌نویسی که عوض یا حذف شده است
        by_author = request.status == "approved" and request.enforce_sod and await self._by_author(uow, draft, request)
        approved = request.status == "approved" and not by_author
        values = {"status": "approved"} if approved else {"status": "editing", "approval_request_id": None}
        await self._drafts.set(uow, draft["id"], values)
        outcome = "approved_by_author" if by_author else request.status
        audited(
            uow,
            "ledger.journal_draft.decided",
            draft["id"],
            draft["company_id"],
            outcome=outcome,
            approval_request_id=request.id,
        )

    async def _by_author(self, uow: UnitOfWork, draft: RowMapping, request: ApprovalRequestOut) -> bool:
        """آیا یکی از تأییدکنندگان خودش این سند را نوشته یا ویرایش کرده است؟

        `core` فقط درخواست‌دهنده و سازنده را می‌شناسد. نویسنده‌ای که همین حالا تأیید می‌کند ۴۰۳ می‌گیرد و تصمیمش ثبت
        نمی‌شود. اگر گام پیشین را نویسنده‌ای تأیید کرده باشد، تأیید به حساب نمی‌آید و سند به ویرایش برمی‌گردد.
        """
        authors = await with_key_makers(uow, {draft["created_by"], *draft["edited_by"]})
        if uow.ctx.principal.user_id in authors:
            details = {"approval_request_id": request.id}
            uow.record_audit(
                AuditEntry(
                    action="core.sod.violation",
                    outcome="denied",
                    resource_type=DOC_TYPE,
                    resource_id=draft["id"],
                    company_id=draft["company_id"],
                    details=details,
                )
            )
            raise ProblemError(ErrorCode.SOD_VIOLATION)
        return any(d.decision == "approve" and d.decided_by in authors for d in request.decisions)


async def with_key_makers(uow: UnitOfWork, people: Collection[UUID | None]) -> set[UUID]:
    """همین کسان، و برای حساب سرویس، سازندگان کلیدهایش: با همان کلید خودشان می‌توانستند همین کار را بکنند."""
    named = {person for person in people if person is not None}
    if not named:
        return named
    keys = ApiKeyService().listing().subquery()
    makers = await uow.session.scalars(select(keys.c.created_by).where(keys.c.user_id.in_(named)))
    return named | set(makers)
