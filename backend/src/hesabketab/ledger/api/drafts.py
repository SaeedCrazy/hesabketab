"""سند دستی: پیش‌نویس، ویرایش، ارسال، بررسی، رونوشت، ابطال و برگشت (۰۳ §۵-۳ و §۶-۲).

پیش‌نویس دفتر نیست و می‌تواند ناقص باشد. ارسال همان موتور ثبت ماژول‌ها را صدا می‌زند، پس همهٔ قاعده‌های دفتر برای سند دستی هم
برقرار است، به‌اضافهٔ دروازهٔ تأیید (`journal_approval`). این سرویس مجوز را خودش می‌سنجد، برای سرسند و تک‌تک سطرها، چون
شعبه‌ها را فقط خودش می‌خواند.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final, Literal, Self
from uuid import UUID

from pydantic import Field, StrictBool, model_validator
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.core.api import (
    ApprovalService,
    AttachmentService,
    OwnerRef,
    SodService,
    actor_id,
    register_attachment_owner,
)
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.money import Amount, AmountUnit, Qty, Rate
from hesabketab.ledger.api.access import audited, forbid_assistant_actor, same_version, today
from hesabketab.ledger.api.journal_access import (
    JOURNAL_CREATE,
    JOURNAL_POST,
    JOURNAL_REVERSE,
    JOURNAL_REVIEW,
    JOURNAL_VOID,
    Problems,
    may_post_soft_closed,
    permit_voucher,
    sees_voucher,
)
from hesabketab.ledger.api.journal_approval import DraftApproval, with_key_makers
from hesabketab.ledger.api.journals import JournalOut, JournalQuery
from hesabketab.ledger.api.posting import (
    DOC_TYPE,
    OWN,
    AccountRef,
    DimensionRef,
    LedgerPostingService,
    OwnVoucher,
    PostingLine,
    PostingRequest,
    PostingResult,
    ProblemItem,
)
from hesabketab.ledger.api.posting_lines import DimensionResolver
from hesabketab.ledger.domain.fields import Currency, Identifier, Reason
from hesabketab.ledger.infra.company import minor_units_of
from hesabketab.ledger.infra.drafts import DraftRepository
from hesabketab.ledger.infra.journals import JournalRepository
from hesabketab.ledger.infra.mapping import MappingRepository
from hesabketab.ledger.infra.posting import PostingRepository
from hesabketab.ledger.infra.rates import RateRepository
from hesabketab.ledger.infra.tables_posting import DIMS

__all__ = [
    "DraftCopy",
    "DraftCreate",
    "DraftLine",
    "DraftUpdate",
    "DraftValidation",
    "JournalReverseIn",
    "JournalVoidIn",
    "ManualJournalService",
    "SubmitOut",
]

type CreatedVia = Literal["user", "api", "recurring", "copy", "import", "assistant"]
type ManualType = Literal["manual", "adjustment", "prior_period_adjustment"]

MAX_DRAFT_LINES: Final = 2000
_DRAFT: Final = "ledger.journal_draft"
_CREATE_POST_RULE: Final = "ledger.journal.create_post"  # کد قاعدهٔ «ثبت‌کننده ≠ سازنده» که کسب‌وکار شاید بسازد
_MANUAL_TYPES: Final = frozenset({"manual", "adjustment", "prior_period_adjustment", "recurring"})
_COPIED_TYPES: Final = frozenset({"adjustment", "prior_period_adjustment"})
_ZERO: Final = Decimal(0)
_EDITED: Final = "پیش‌نویس سند پس از درخواست تأیید عوض شد"
_DISCARDED: Final = "پیش‌نویس سند حذف شد"
_LINE_POINTER: Final = re.compile(r"/lines/(\d+)/(account|amount|dimensions)(?:_base|/account_id)?(?:/(\d+))?(?:/\w+)?")


# ---------------------------------------------------------------- ورودی و خروجی


class DraftLine(Dto):
    """یک سطر پیش‌نویس. مبلغ فقط در یکی از دو طرف می‌آید؛ حساب و مبلغ تا پیش از ارسال می‌توانند خالی باشند."""

    account_id: UUID | None = Field(default=None, description="May stay empty until the draft is submitted.")
    branch_id: UUID | None = Field(default=None, description="null: the branch of the voucher.")
    debit: Amount = Field(default=_ZERO, ge=0, description="In the currency of the line.")
    credit: Amount = Field(default=_ZERO, ge=0)
    currency: Currency | None = Field(default=None, description="null: the base currency of the fiscal year.")
    exchange_rate: Rate | None = Field(default=None, gt=0, description="null: the rate of the voucher date.")
    rate_type: Identifier | None = Field(default=None, description="null: the default rate type of the company.")
    dimensions: dict[Identifier, UUID] = Field(
        default_factory=dict,
        max_length=6,
        description="Dimension type to its value. When another module owns the type (a person, a bank account), "
        "the id of that record works too.",
    )
    quantity: Qty | None = Field(default=None, ge=0)
    description: str | None = Field(default=None, max_length=500)

    @model_validator(mode="after")
    def _one_sided(self) -> Self:
        if self.debit and self.credit:
            raise ValueError("a line is a debit or a credit, not both")
        return self


class DraftUpdate(Dto):
    branch_id: UUID | None = Field(default=None, description="null: the voucher belongs to the whole company.")
    journal_date: IsoDate
    journal_type: ManualType = "manual"
    description: str = Field(default="", max_length=1000)
    lines: list[DraftLine] = Field(default_factory=list, max_length=MAX_DRAFT_LINES)


class DraftCreate(DraftUpdate):
    company_id: UUID


class DraftCopy(Dto):
    journal_date: IsoDate | None = Field(default=None, description="null: today in Tehran.")
    description: str | None = Field(default=None, max_length=1000, description="null: the same text.")
    reversed_sides: StrictBool = Field(default=False, description="Debit becomes credit, with the original rates.")


class DraftValidation(Dto):
    problems: list[ProblemItem] = Field(description="Empty: the voucher can be posted now.")


class SubmitOut(Dto):
    """نتیجهٔ ارسال: یا سند ثبت شد، یا تأیید می‌خواهد و پس از تأیید باید دوباره فرستاده شود."""

    outcome: Literal["posted", "pending_approval"]
    approval_request_id: UUID | None = Field(description="The open request, or the approval used for posting.")
    posting: PostingResult | None = Field(description="null while the approval is pending.")


class JournalVoidIn(Dto):
    reason: Reason


class JournalReverseIn(Dto):
    date: IsoDate = Field(description="Date of the reversing voucher; not before the original.")
    description: str | None = Field(default=None, min_length=1, max_length=1000)


@dataclass(frozen=True, slots=True)
class _Resolved:
    """ارجاع‌های پیش‌نویس پس از سنجش."""

    rate_types: Mapping[str, UUID]
    slots: Sequence[Mapping[int, UUID]]  # برای هر سطر: جایگاه تفصیلی ← مقدار


# ---------------------------------------------------------------- سرویس


class ManualJournalService:
    def __init__(self) -> None:
        self._drafts = DraftRepository()
        self._journals = JournalRepository()
        self._posting = PostingRepository()
        self._query = JournalQuery()
        self._ledger = LedgerPostingService()
        self._approvals = ApprovalService()
        self._attachments = AttachmentService()

    # ------------------------------------------------------------ پیش‌نویس

    async def validate(self, uow: UnitOfWork, cmd: DraftCreate) -> list[ProblemItem]:
        """همهٔ ایرادهایی که ارسال همین سند می‌گرفت، بی نوشتن. جای هر ایراد در همین بدنه است."""
        await permit_voucher(uow, JOURNAL_CREATE, cmd.company_id, _branches(cmd.branch_id, cmd.lines))
        problems = _unfinished(cmd.lines)
        if problems:
            return problems.items
        journal_id = uuid7()
        override = await may_post_soft_closed(uow, cmd.company_id)
        request = _request(cmd.company_id, journal_id, cmd, await _refs(uow, cmd.lines), override=override)
        own = OwnVoucher(journal_id=journal_id, journal_type=cmd.journal_type)
        found = await self._ledger.problems_of(uow, request, own)
        return [item.model_copy(update={"pointer": _pointer(item.pointer, cmd.lines)}) for item in found]

    async def create_draft(self, uow: UnitOfWork, cmd: DraftCreate) -> JournalOut:
        """پیش‌نویس تازه. منشأ آن از کنشگر معلوم می‌شود، نه از بدنه: کاربر، کلید API یا دستیار (INV-LED-45)."""
        await permit_voucher(uow, JOURNAL_CREATE, cmd.company_id, _branches(cmd.branch_id, cmd.lines))
        return await self._create(uow, cmd, _origin(uow))

    async def update_draft(self, uow: UnitOfWork, draft_id: UUID, cmd: DraftUpdate, row_version: int) -> JournalOut:
        """جایگزینی کامل پیش‌نویس. درخواست تأیید باز لغو و تأیید پیشین بی‌اثر می‌شود."""
        forbid_assistant_actor(uow)
        found = await self._editable(uow, draft_id, row_version)
        await permit_voucher(uow, JOURNAL_CREATE, found["company_id"], _branches(cmd.branch_id, cmd.lines))
        row = await self._reopened(uow, found, _EDITED)
        resolved = await self._resolve(uow, row["company_id"], cmd)
        editor = actor_id(uow)
        authors = [*row["edited_by"]]
        if editor != row["created_by"] and editor not in authors:
            authors.append(editor)
        values = {
            "branch_id": cmd.branch_id,
            "journal_date": cmd.journal_date,
            "journal_type": cmd.journal_type,
            "description": cmd.description,
            "status": "editing",
            "approval_request_id": None,
            "edited_by": authors,
        }
        await self._drafts.set(uow, draft_id, values)
        await self._drafts.clear_lines(uow, draft_id)
        await self._drafts.insert_lines(uow, _line_rows(row["company_id"], draft_id, cmd.lines, resolved))
        audited(uow, f"{_DRAFT}.updated", draft_id, row["company_id"], **_summary(cmd))
        return await self._out(uow, draft_id)

    async def discard_draft(self, uow: UnitOfWork, draft_id: UUID, row_version: int) -> None:
        """پیش‌نویس در دفتر نبوده است، پس پاک می‌شود. پیوست‌هایش آزاد و درخواست تأیید بازش لغو می‌شود."""
        forbid_assistant_actor(uow)
        found = await self._editable(uow, draft_id, row_version)
        row = await self._reopened(uow, found, _DISCARDED)
        await self._attachments.release_links(uow, OwnerRef(DOC_TYPE, draft_id))
        await self._drafts.delete(uow, draft_id)
        audited(
            uow,
            f"{_DRAFT}.discarded",
            draft_id,
            row["company_id"],
            date=row["journal_date"],
            description=row["description"],
            created_by=row["created_by"],
        )

    async def copy_to_draft(
        self, uow: UnitOfWork, journal_id: UUID, copy: DraftCopy | None = None, *, reversed_sides: bool = False
    ) -> JournalOut:
        """پیش‌نویس تازه از روی سند. رونوشت عادی نرخ روز خودش را می‌گیرد و رونوشت قرینه نرخ اصل را، تا اثر آن صفر شود."""
        copy = copy or DraftCopy(reversed_sides=reversed_sides)
        source = await self._query.visible(uow, journal_id)
        if source["line_count"] > MAX_DRAFT_LINES:
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_TOO_MANY_LINES, params={"max": MAX_DRAFT_LINES})
        cmd = DraftCreate(
            company_id=source["company_id"],
            branch_id=source["branch_id"],
            journal_date=copy.journal_date or today(),
            journal_type=source["journal_type"] if source["journal_type"] in _COPIED_TYPES else "manual",
            description=source["description"] if copy.description is None else copy.description,
            lines=await self._copied_lines(uow, source, reversed_sides=copy.reversed_sides),
        )
        await permit_voucher(uow, JOURNAL_CREATE, cmd.company_id, _branches(cmd.branch_id, cmd.lines))
        return await self._create(uow, cmd, await self._copy_origin(uow, source), copied_from=journal_id)

    # ------------------------------------------------------------ ارسال

    async def submit(self, uow: UnitOfWork, draft_id: UUID, row_version: int) -> SubmitOut:
        """پیش‌نویس ← سند موقت، یا درخواست تأیید. شناسهٔ سند همان شناسهٔ پیش‌نویس است و پیش‌نویس پاک می‌شود.

        پس از تأیید، کسی که مجوز ثبت دارد دوباره می‌فرستد. اگر در این میان محتوا (حتی نرخ روز) عوض شده باشد، تأیید تازه
        خواسته می‌شود.
        """
        forbid_assistant_actor(uow)
        draft = await self._drafts.get(uow, draft_id, lock=True)
        if draft is None:
            raise await self._gone(uow, draft_id)
        if draft["created_via"] == "assistant" and not _is_person(uow):
            raise ProblemError(ErrorCode.ASSISTANT_PRINCIPAL_WRITE_FORBIDDEN)  # پیشنهاد دستیار را انسان می‌فرستد
        cmd = await self._stored(uow, draft)
        branches = _branches(cmd.branch_id, cmd.lines)
        if not await sees_voucher(uow, draft["company_id"], branches):
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_NOT_FOUND)
        await permit_voucher(uow, JOURNAL_POST, draft["company_id"], branches)
        same_version(draft, row_version)
        if draft["status"] == "pending_approval":
            request_id = draft["approval_request_id"]
            return SubmitOut(outcome="pending_approval", approval_request_id=request_id, posting=None)
        await self._two_people(uow, draft)
        return await self._send(uow, draft, cmd)

    @staticmethod
    async def _two_people(uow: UnitOfWork, draft: RowMapping) -> None:
        """قاعدهٔ «سازنده ثبت نمی‌کند»، اگر کسب‌وکار آن را روشن کرده باشد.

        سازنده هر کسی است که محتوا را نوشته: سازندهٔ پیش‌نویس، ویرایش‌کننده‌ها و سازندهٔ کلیدی که با آن نوشته شده است.
        فرستنده هم، اگر با کلید آمده، سازندهٔ همان کلید را با خود دارد.
        """
        sender = {actor_id(uow)}
        if not _is_person(uow):
            sender = await with_key_makers(uow, sender)
        authors = await with_key_makers(uow, {draft["created_by"], *draft["edited_by"]})
        for person in sorted(sender & authors):
            await SodService().check_actor(
                uow, _CREATE_POST_RULE, actor=person, previous_actor=person, company_id=draft["company_id"]
            )

    async def _send(self, uow: UnitOfWork, draft: RowMapping, cmd: DraftUpdate) -> SubmitOut:
        _unfinished(cmd.lines).raise_if_any()
        gate = DraftApproval(draft)
        own = OwnVoucher(
            journal_id=draft["id"],
            journal_type=draft["journal_type"],
            approval=gate,
            legacy_ref=draft["legacy_ref"],
            recurring_journal_id=draft["recurring_journal_id"],
        )
        company_id = draft["company_id"]
        # ثبت دستی در دورهٔ نیمه‌بسته برای دارندهٔ مجوزش باز است و خواست جداگانه نمی‌خواهد
        override = await may_post_soft_closed(uow, company_id)
        refs = await _refs(uow, cmd.lines)
        request = _request(company_id, draft["id"], cmd, refs, override=override, unit=draft["input_amount_unit"])
        try:
            voucher = await self._ledger.prepare(uow, request, own)
        except ProblemError as exc:
            exc.errors = [
                FieldError(pointer=_pointer(error.pointer, cmd.lines), code=error.code) for error in exc.errors or ()
            ]
            raise
        if await gate.missing(uow, voucher):
            request_id = await gate.request(uow, voucher)
            values = {"status": "pending_approval", "approval_request_id": request_id}
            await self._drafts.set(uow, draft["id"], values)
            audited(uow, f"{_DRAFT}.submitted", draft["id"], company_id, approval_request_id=request_id)
            return SubmitOut(outcome="pending_approval", approval_request_id=request_id, posting=None)
        await self._attachments.lock_links(uow, OwnerRef(DOC_TYPE, draft["id"]))
        await gate.confirm_files(uow)
        result = await self._ledger.commit(uow, voucher)
        await self._drafts.delete(uow, draft["id"])
        details = {"created_by": draft["created_by"], "edited_by": draft["edited_by"], "via": draft["created_via"]}
        audited(uow, f"{_DRAFT}.submitted", draft["id"], company_id, reference=result.reference_text, **details)
        approval_id = await gate.approved(uow, voucher)
        return SubmitOut(outcome="posted", approval_request_id=approval_id, posting=result)

    # ------------------------------------------------------------ سند ثبت‌شده

    async def mark_reviewed(self, uow: UnitOfWork, journal_id: UUID) -> None:
        """علامت بررسی سند موقت، یک بار. ثبت‌کننده سند خودش را بررسی نمی‌کند، حتی با کلید API خودش."""
        forbid_assistant_actor(uow)
        await self._permitted(uow, journal_id, JOURNAL_REVIEW)
        row = await self._posting.journal(uow, journal_id, lock="reverse")
        if row is None:
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_NOT_FOUND)
        reviewer = actor_id(uow)
        if row["reviewed_at"] is not None:
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_ALREADY_REVIEWED)
        if row["status"] != "temporary":
            raise ProblemError(ErrorCode.STATE_INVALID_TRANSITION)
        if reviewer in await with_key_makers(uow, {row["posted_by"]}):
            uow.record_audit(
                AuditEntry(
                    action="core.sod.violation",
                    outcome="denied",
                    resource_type=DOC_TYPE,
                    resource_id=journal_id,
                    company_id=row["company_id"],
                )
            )
            raise ProblemError(ErrorCode.SOD_VIOLATION)
        await self._journals.mark_reviewed(uow, journal_id, reviewer)
        audited(uow, f"{DOC_TYPE}.reviewed", journal_id, row["company_id"], reference=row["reference_text"])

    async def void(self, uow: UnitOfWork, journal_id: UUID, *, reason: str) -> PostingResult:
        """ابطال سند دستی موقت. سند ماژول‌های دیگر از سند مبدأ خودش باطل می‌شود."""
        await self._own_voucher(uow, journal_id, JOURNAL_VOID)
        return await self._ledger.void(uow, journal_id, reason=reason, caller_module=OWN)

    async def reverse(
        self, uow: UnitOfWork, journal_id: UUID, *, on: date, description: str | None = None
    ) -> PostingResult:
        """سند معکوس برای سند دستی، موقت یا قطعی."""
        row = await self._own_voucher(uow, journal_id, JOURNAL_REVERSE)
        return await self._ledger.reverse(
            uow,
            journal_id,
            on=on,
            caller_module=OWN,
            description=description,
            soft_close_override=await may_post_soft_closed(uow, row["company_id"]),
        )

    async def _own_voucher(self, uow: UnitOfWork, journal_id: UUID, permission: str) -> RowMapping:
        """سند دستی یا برگشت آن. افتتاحیه، اختتامیه و تسعیر کار خود بستن دوره است و از این صفحه برنمی‌گردد."""
        forbid_assistant_actor(uow)
        row = await self._permitted(uow, journal_id, permission)
        manual = row["journal_type"] in _MANUAL_TYPES | {"reversal", "void"}
        if row["source_module"] != OWN or not manual:
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_REVERSE_VIA_SOURCE, params={"module": row["source_module"]})
        return row

    async def _permitted(self, uow: UnitOfWork, journal_id: UUID, permission: str) -> RowMapping:
        """سند ثبت‌شده‌ای که کنشگر می‌بیند (وگرنه ۴۰۴) و این مجوز را برای همهٔ شعبه‌هایش دارد (وگرنه ۴۰۳)."""
        row = await self._query.visible(uow, journal_id)
        if row["kind"] != "journal":
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_NOT_FOUND)
        branches = await self._journals.branches(uow, journal_id)
        await permit_voucher(uow, permission, row["company_id"], dict.fromkeys(branches, "/id"))
        return row

    # ------------------------------------------------------------ درون سرویس

    async def _create(
        self, uow: UnitOfWork, cmd: DraftCreate, via: CreatedVia, *, copied_from: UUID | None = None
    ) -> JournalOut:
        resolved = await self._resolve(uow, cmd.company_id, cmd)
        draft_id = uuid7()
        row = {
            "id": draft_id,
            "company_id": cmd.company_id,
            "branch_id": cmd.branch_id,
            "journal_date": cmd.journal_date,
            "journal_type": cmd.journal_type,
            "description": cmd.description,
            "created_via": via,
            "created_by": actor_id(uow),
        }
        await self._drafts.insert(uow, [row])
        await self._drafts.insert_lines(uow, _line_rows(cmd.company_id, draft_id, cmd.lines, resolved))
        details = _summary(cmd) | {"via": via, "copied_from": copied_from}
        audited(
            uow, f"{_DRAFT}.created", draft_id, cmd.company_id, **{k: v for k, v in details.items() if v is not None}
        )
        return await self._out(uow, draft_id)

    async def _out(self, uow: UnitOfWork, draft_id: UUID) -> JournalOut:
        """پیش‌نویسی که همین حالا نوشته شد؛ نویسنده آن را می‌بیند، هرچند مجوز خواندن بقیهٔ سندها را نداشته باشد."""
        return await self._query.shown(uow, (await self._journals.rows(uow, [draft_id]))[draft_id])

    async def _editable(self, uow: UnitOfWork, draft_id: UUID, row_version: int) -> RowMapping:
        """پیش‌نویسی که کنشگر می‌بیند و می‌تواند بنویسد، بی قفل. سند ثبت‌شده دیگر ویرایش نمی‌شود."""
        branches = await self._journals.branches(uow, draft_id)
        row = await self._drafts.get(uow, draft_id)
        if row is None:
            raise await self._gone(uow, draft_id)
        if not await sees_voucher(uow, row["company_id"], branches):
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_NOT_FOUND)
        await permit_voucher(uow, JOURNAL_CREATE, row["company_id"], dict.fromkeys(branches, "/branch_id"))
        same_version(row, row_version)
        return row

    async def _reopened(self, uow: UnitOfWork, seen: RowMapping, reason: str) -> RowMapping:
        """پیش‌نویس قفل‌شده، پس از لغو درخواست تأیید باز.

        ترتیب قفل همان ترتیب تصمیم تأییدکننده است: نخست درخواست، سپس پیش‌نویس. اگر میان خواندن و قفل چیزی عوض شده باشد
        نسخه کهنه است و لغو هم با همین تراکنش برمی‌گردد.
        """
        if seen["status"] == "pending_approval":
            await self._approvals.withdraw(uow, DOC_TYPE, seen["id"], reason)
        row = await self._drafts.get(uow, seen["id"], lock=True)
        if row is None:
            raise await self._gone(uow, seen["id"])
        same_version(row, seen["row_version"])
        return row

    async def _gone(self, uow: UnitOfWork, draft_id: UUID) -> ProblemError:
        """پیش‌نویسی که نیست: یا همین حالا ثبت شده، یا هرگز نبوده یا کنشگر آن را نمی‌بیند."""
        try:
            row = await self._query.visible(uow, draft_id)
        except ProblemError as exc:
            return exc
        return ProblemError(ErrorCode.LEDGER_JOURNAL_ALREADY_POSTED, params={"reference": row["reference_text"]})

    async def _stored(self, uow: UnitOfWork, draft: RowMapping) -> DraftUpdate:
        """پیش‌نویس ذخیره‌شده به شکل همان بدنهٔ ورودی."""
        rows = list((await uow.session.execute(self._journals.draft_lines(draft["id"]).order_by("line_no"))).mappings())
        # نوع سند در پیش‌نویس تکرارشونده در فهرست ورودی نیست و از خود ردیف خوانده می‌شود
        return DraftUpdate(
            branch_id=draft["branch_id"],
            journal_date=draft["journal_date"],
            description=draft["description"],
            lines=await self._as_lines(uow, rows),
        )

    async def _copy_origin(self, uow: UnitOfWork, source: RowMapping) -> CreatedVia:
        """رونوشت با کلید API از پیشنهاد دستیار هنوز پیشنهاد دستیار است؛ وگرنه کلید با یک رونوشت آن را می‌فرستاد."""
        if _origin(uow) == "assistant":
            return "assistant"
        if source["kind"] == "draft" and not _is_person(uow):
            draft = await self._drafts.get(uow, source["id"])
            if draft is not None and draft["created_via"] == "assistant":
                return "assistant"
        return "copy"

    async def _copied_lines(self, uow: UnitOfWork, source: RowMapping, *, reversed_sides: bool) -> list[DraftLine]:
        draft = source["kind"] == "draft"
        stmt = (self._journals.draft_lines if draft else self._journals.journal_lines)(source["id"])
        rows = list((await uow.session.execute(stmt.order_by("line_no"))).mappings())
        rows = [row for row in rows if row["line_kind"] != "rounding"]  # هنگام ثبت از نو حساب می‌شود
        for row in rows:
            if row["line_kind"] == "base_adjustment":  # سطر تسعیر مبلغ معامله ندارد و سند دستی آن را نمی‌پذیرد
                raise ProblemError(
                    ErrorCode.LEDGER_JOURNAL_LINE_AMOUNT_INVALID, params={"line": row["line_no"], "reason": "base_only"}
                )
        lines = await self._as_lines(uow, rows, source["base_currency"])
        if reversed_sides:
            return [line.model_copy(update={"debit": line.credit, "credit": line.debit}) for line in lines]
        return [line.model_copy(update={"exchange_rate": None}) for line in lines]

    async def _as_lines(
        self, uow: UnitOfWork, rows: Sequence[Mapping[Any, Any]], base_currency: str | None = None
    ) -> list[DraftLine]:
        ids = {row[name] for row in rows for name in DIMS if row[name] is not None}
        values = await self._journals.dimensions(uow, ids)
        lines = []
        for row in rows:
            named = [values[row[name]] for name in DIMS if row[name] is not None]
            lines.append(
                DraftLine(
                    account_id=row["account_id"],
                    branch_id=row["branch_id"],
                    debit=row["debit_txn"],
                    credit=row["credit_txn"],
                    currency=row["currency"],
                    exchange_rate=None if row["currency"] == base_currency else row["exchange_rate"],
                    rate_type=row["rate_type"],
                    dimensions={value["type_code"]: value["id"] for value in named},
                    quantity=row["quantity"],
                    description=row["description"],
                )
            )
        return lines

    # ------------------------------------------------------------ سنجش ارجاع‌ها

    async def _resolve(self, uow: UnitOfWork, company_id: UUID, cmd: DraftUpdate) -> _Resolved:
        """پیش‌نویس می‌تواند ناقص و نامتراز باشد، ولی به چیزی که نیست یا مال شرکت دیگری است ارجاع نمی‌دهد."""
        problems = Problems()
        await self._check_branches(uow, company_id, cmd, problems)
        await self._check_accounts(uow, company_id, cmd.lines, problems)
        await _check_currencies(uow, cmd.lines, problems)
        rate_types = await _rate_types(uow, cmd.lines, problems)
        slots = await _slots(uow, company_id, cmd.lines, problems)
        problems.raise_if_any()
        return _Resolved(rate_types, slots)

    @staticmethod
    async def _check_branches(uow: UnitOfWork, company_id: UUID, cmd: DraftUpdate, problems: Problems) -> None:
        named = [branch_id for branch_id in _branches(cmd.branch_id, cmd.lines) if branch_id is not None]
        known = await MappingRepository().branches(uow, company_id, named) if named else set()
        if cmd.branch_id is not None and cmd.branch_id not in known:
            problems.add("/branch_id", ErrorCode.REFERENCE_NOT_FOUND)
        for i, line in enumerate(cmd.lines):
            if line.branch_id is not None and line.branch_id not in known:
                problems.add(f"/lines/{i}/branch_id", ErrorCode.REFERENCE_NOT_FOUND)

    async def _check_accounts(
        self, uow: UnitOfWork, company_id: UUID, lines: Sequence[DraftLine], problems: Problems
    ) -> None:
        named = {line.account_id for line in lines if line.account_id is not None}
        known = await self._posting.accounts(uow, company_id, named, lock=False) if named else {}
        for i, line in enumerate(lines):
            if line.account_id is not None and line.account_id not in known:
                problems.add(f"/lines/{i}/account_id", ErrorCode.REFERENCE_NOT_FOUND)


async def _check_currencies(uow: UnitOfWork, lines: Sequence[DraftLine], problems: Problems) -> None:
    known = await minor_units_of(uow, {line.currency for line in lines if line.currency})
    for i, line in enumerate(lines):
        if line.currency and known[line.currency] is None:
            problems.add(f"/lines/{i}/currency", ErrorCode.REFERENCE_NOT_FOUND)


async def _rate_types(uow: UnitOfWork, lines: Sequence[DraftLine], problems: Problems) -> dict[str, UUID]:
    types = await RateRepository().types_by_code(uow, {line.rate_type for line in lines if line.rate_type})
    for i, line in enumerate(lines):
        if line.rate_type is not None and line.rate_type not in types:
            problems.add(f"/lines/{i}/rate_type", ErrorCode.REFERENCE_NOT_FOUND)
    return {code: row["id"] for code, row in types.items()}


async def _refs(uow: UnitOfWork, lines: Sequence[DraftLine]) -> list[tuple[DimensionRef, ...]]:
    """ارجاع‌های تفصیلی هر سطر. شناسه یا مال خود مقدار است یا مال رکورد ماژول صاحبش؛ هر دو یکتای جهانی‌اند و با هم
    اشتباه نمی‌شوند."""
    named = {chosen for line in lines for chosen in line.dimensions.values()}
    values = await PostingRepository().dimension_values(uow, named) if named else {}
    return [
        tuple(
            DimensionRef(type_code=code, value_id=chosen)
            if chosen in values
            else DimensionRef(type_code=code, entity_id=chosen)
            for code, chosen in line.dimensions.items()
        )
        for line in lines
    ]


async def _slots(
    uow: UnitOfWork, company_id: UUID, lines: Sequence[DraftLine], problems: Problems
) -> list[dict[int, UUID]]:
    """جایگاه هر تفصیلی. مقدار غیرفعال یا گروه تا هنگام ارسال پذیرفته است."""
    refs = [(i, ref) for i, line in enumerate(await _refs(uow, lines)) for ref in line]
    found = await DimensionResolver(uow, company_id, dry_run=False).resolve([ref for _, ref in refs])
    slots: list[dict[int, UUID]] = [{} for _ in lines]
    for (i, ref), value in zip(refs, found, strict=True):
        pointer = f"/lines/{i}/dimensions/{ref.type_code}"
        if isinstance(value, str):
            problems.add(pointer, ErrorCode.REFERENCE_NOT_FOUND)
        elif value["slot"] in slots[i]:
            problems.add(pointer, ErrorCode.LEDGER_DIMENSION_INVALID, slot=value["slot"], reason="slot_taken")
        else:
            slots[i][value["slot"]] = value["id"]
    return slots


# ---------------------------------------------------------------- پیوست سند


class _VoucherAttachments:
    """پیوست سند را هر کس که سند را می‌بیند می‌بیند و فقط تا پیش از ارسال عوض می‌شود: تأییدکننده همان فایل‌هایی را می‌بیند
    که در سند ثبت‌شده برای همیشه می‌مانند."""

    async def allows(self, uow: UnitOfWork, owner_id: UUID, action: Literal["read", "edit"]) -> bool:
        """اجازهٔ «ویرایش» پیش‌نویس را تا پایان تراکنش ثابت نگه می‌دارد، پس فایل میان سنجش و پیوند زیر دست تأییدکننده عوض
        نمی‌شود. پیش‌نویسی که همان لحظه فرستاده یا ویرایش می‌شود `core.concurrency.locked` می‌گیرد، نه انتظار: ارسال هم
        آخر کار پیوست‌ها را قفل می‌کند و انتظار دوطرفه بن‌بست بود."""
        try:
            row = await JournalQuery().visible(uow, owner_id)
        except ProblemError:
            return False
        if action == "read":
            return True
        if await DraftRepository().hold(uow, owner_id) != "editing":
            return False
        branches: Collection[UUID | None] = await JournalRepository().branches(uow, owner_id)
        return all(
            [
                await current_authorizer().holds(uow, JOURNAL_CREATE, ScopeRef(row["company_id"], branch_id))
                for branch_id in branches
            ]
        )


register_attachment_owner(DOC_TYPE, _VoucherAttachments())


# ---------------------------------------------------------------- کمکی


def _is_person(uow: UnitOfWork) -> bool:
    return uow.ctx.principal.kind == "user" and uow.ctx.principal.api_key_id is None


def _origin(uow: UnitOfWork) -> CreatedVia:
    if uow.ctx.actor_via != "direct":
        return "assistant"
    return "user" if _is_person(uow) else "api"


def _branches(header: UUID | None, lines: Sequence[DraftLine]) -> dict[UUID | None, str]:
    """شعبه‌های سند با جای نخستین هرکدام در بدنه؛ سطر بی‌شعبه همان شعبهٔ سرسند را دارد."""
    found: dict[UUID | None, str] = {header: "/branch_id"}
    for i, line in enumerate(lines):
        if line.branch_id is not None:
            found.setdefault(line.branch_id, f"/lines/{i}/branch_id")
    return found


def _unfinished(lines: Sequence[DraftLine]) -> Problems:
    """آنچه پیش از ارسال باید کامل شود. تا کامل نشود بقیهٔ قاعده‌ها معنی ندارد."""
    problems = Problems()
    if len(lines) < 2:  # noqa: PLR2004 — سند دوطرفه است
        problems.add("/lines", ErrorCode.VALIDATION_MISSING)
    for i, line in enumerate(lines):
        if line.account_id is None:
            problems.add(f"/lines/{i}/account_id", ErrorCode.VALIDATION_MISSING)
    return problems


def _request(
    company_id: UUID,
    journal_id: UUID,
    cmd: DraftUpdate,
    dimensions: Sequence[tuple[DimensionRef, ...]],
    *,
    override: bool,
    unit: AmountUnit | None = None,
) -> PostingRequest:
    lines = tuple(
        PostingLine(
            account=AccountRef(account_id=line.account_id),
            side="credit" if line.credit else "debit",
            amount=line.credit or line.debit,
            currency=line.currency,
            exchange_rate=line.exchange_rate,
            rate_type=line.rate_type,
            branch_id=line.branch_id,
            dimensions=refs,
            quantity=line.quantity,
            description=line.description,
        )
        for line, refs in zip(cmd.lines, dimensions, strict=True)
    )
    return PostingRequest(
        company_id=company_id,
        source_module=OWN,
        source_doc_type=_DRAFT,
        source_doc_id=journal_id,
        journal_date=cmd.journal_date,
        branch_id=cmd.branch_id,
        description=cmd.description,
        lines=lines,
        input_amount_unit=unit,
        soft_close_override=override,
    )


def _pointer(pointer: str, lines: Sequence[DraftLine]) -> str:
    """جای ایراد موتور ثبت در بدنهٔ پیش‌نویس: آن‌جا حساب و مبلغ شکل دیگری دارند و سطر گرد کردن اصلاً نیست."""
    if pointer.startswith("/rounding"):
        return "/lines"
    match = _LINE_POINTER.fullmatch(pointer)
    if match is None:
        return pointer
    index, name = int(match[1]), match[2]
    if name == "account":
        return f"/lines/{index}/account_id"
    if name == "dimensions":
        chosen = list(lines[index].dimensions)
        return f"/lines/{index}/dimensions" + (f"/{chosen[int(match[3])]}" if match[3] else "")
    return f"/lines/{index}/{'credit' if lines[index].credit else 'debit'}"


def _line_rows(
    company_id: UUID, draft_id: UUID, lines: Sequence[DraftLine], resolved: _Resolved
) -> list[dict[str, Any]]:
    return [
        {
            "id": uuid7(),
            "draft_id": draft_id,
            "line_no": i,
            "company_id": company_id,
            "account_id": line.account_id,
            "branch_id": line.branch_id,
            **{name: slots.get(slot) for slot, name in enumerate(DIMS, start=1)},
            "currency": line.currency,
            "exchange_rate": line.exchange_rate,
            "rate_type_id": None if line.rate_type is None else resolved.rate_types[line.rate_type],
            "debit_txn": line.debit,
            "credit_txn": line.credit,
            "quantity": line.quantity,
            "description": line.description,
        }
        for i, (line, slots) in enumerate(zip(lines, resolved.slots, strict=True), start=1)
    ]


def _summary(cmd: DraftUpdate) -> dict[str, Any]:
    return {"date": cmd.journal_date, "type": cmd.journal_type, "lines": len(cmd.lines), "description": cmd.description}
