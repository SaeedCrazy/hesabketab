"""موتور ثبت در دفتر کل (۰۳ §۵-۲ تا §۵-۴؛ INV-LED-01 تا 13، 19، 21، 24 تا 27، 40).

همهٔ ماژول‌ها فقط از این راه سند می‌زنند: `LedgerPostingService.post(uow, PostingRequest)`. سرویس تراکنش باز یا بسته
نمی‌کند؛ اگر کار ماژول برگردد سندش هم نیست. مجوز کار با فرمان همان ماژول است و این‌جا دوباره سنجیده نمی‌شود، ولی
مالکیت مبدأ، وضعیت دوره، تأیید سند دستی و بسته بودن دست دستیار همیشه این‌جا سنجیده می‌شود.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from typing import Any, Final, Protocol
from uuid import UUID

from sqlalchemy import RowMapping

from hesabketab.contracts.events.ledger import JournalPosted, JournalReversed, JournalVoided
from hesabketab.core.api import AllocatedNumber, NumberedWrite, NumberingService
from hesabketab.kernel.canonical import decimal_text
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.ledger.api.access import forbid_assistant_actor
from hesabketab.ledger.api.journal_access import Problems, may_post_soft_closed, require_soft_closed
from hesabketab.ledger.api.posting_lines import LineResolver, VoucherContext
from hesabketab.ledger.domain.posting import (
    MAX_EVENT,
    ROUNDING_KEY,
    AccountRef,
    Balance,
    DimensionRef,
    PostedLine,
    PostingLine,
    PostingRequest,
    PostingResult,
    ProblemItem,
    VoucherLine,
    aggregate,
    balance_of,
    fits_amount,
    request_hash,
    rounding_difference,
)
from hesabketab.ledger.domain.words import reason_text
from hesabketab.ledger.infra.posting import ClaimedSource, DayRow, PostingRepository

# `OwnVoucher` و `PreparedVoucher` فقط برای ناحیه‌های خود دفتر کل است و در API ماژول نمی‌آید
__all__ = [
    "AccountRef",
    "DimensionRef",
    "LedgerPostingService",
    "PostedLine",
    "PostingLine",
    "PostingRequest",
    "PostingResult",
    "ProblemItem",
]

DOC_TYPE: Final = "ledger.journal"  # نوع سند در شماره‌گذاری، تأیید، ممیزی و رویداد
OWN: Final = "ledger"


@dataclass(frozen=True, slots=True, kw_only=True)
class OwnVoucher:
    """سندی که خود دفتر کل می‌سازد (دستی، تکرارشونده، بستن سال) و سند مبدأ بیرونی ندارد.

    شناسه از پیش معلوم است: پیش‌نویس و سندش یک شناسه دارند و همین جلوی دو بار ثبت شدن یک پیش‌نویس را می‌گیرد.
    """

    journal_id: UUID
    journal_type: str
    approval: VoucherApproval | None = None  # سند با منشأ «دستی» بی آن ثبت نمی‌شود
    legacy_ref: str | None = None
    legacy_permanent_no: int | None = None
    recurring_journal_id: UUID | None = None
    # سندی که خود دفتر کل از رکورد دیگری می‌سازد (نوبت یک الگو) مبدأ دارد و یکتایی مبدأ جلو ثبت دوبارهٔ آن را می‌گیرد
    keeps_source: bool = False


@dataclass(frozen=True, slots=True)
class PreparedVoucher:
    """سندی که همهٔ قاعده‌ها را گذرانده و فقط شماره و درج مانده است."""

    request: PostingRequest
    kind: RowMapping
    day: DayRow
    lines: tuple[VoucherLine, ...]
    total: Balance
    soft_close_override: bool
    digest: bytes  # درهم درخواست؛ در سند می‌ماند و بازپخش با آن سنجیده می‌شود
    own: OwnVoucher | None = None


class VoucherApproval(Protocol):
    """دروازهٔ تأیید سند دستی. شناسهٔ تأیید معتبر همین محتوا، یا None اگر سیاستی برای این سند نیست؛ وگرنه خطا."""

    async def approved(self, uow: UnitOfWork, voucher: PreparedVoucher) -> UUID | None: ...


class LedgerPostingService:
    def __init__(self) -> None:
        self._posting = PostingRepository()
        self._numbers = NumberingService()

    # ------------------------------------------------------------ ثبت

    async def post(self, uow: UnitOfWork, req: PostingRequest) -> PostingResult:
        """سند یک رویداد ماژول مبدأ. همان درخواست دوباره، پاسخ بار اول است؛ همان مبدأ با محتوای دیگر ۴۰۹."""
        forbid_assistant_actor(uow)
        digest = request_hash(req)
        earlier = await self._posting.claim(
            uow, req.company_id, req.source_module, req.source_doc_type, req.source_doc_id, req.source_event
        )
        if earlier is not None:
            return await self._replayed(uow, earlier.journal_id, same=earlier.request_hash == digest)
        return await self.commit(uow, await self.prepare(uow, req, digest=digest))

    async def validate(self, uow: UnitOfWork, req: PostingRequest) -> list[ProblemItem]:
        """همهٔ ایرادهایی که `post` می‌گرفت، بی نوشتن و بی قفل. خالی یعنی `post` پذیرفته می‌شود: یا سند تازه می‌زند، یا
        همین درخواست پیش‌تر ثبت شده است و همان پاسخ برمی‌گردد."""
        problems = Problems()
        found = await self._posting.of_source(
            uow, req.company_id, req.source_module, req.source_doc_type, req.source_doc_id, req.source_event
        )
        if found is not None:
            if found.request_hash != request_hash(req):
                problems.copy("/source_doc_id", await self._source_conflict(uow, found.journal_id))
            return problems.items
        return await self.problems_of(uow, req)

    async def problems_of(
        self, uow: UnitOfWork, req: PostingRequest, own: OwnVoucher | None = None
    ) -> list[ProblemItem]:
        problems = Problems()
        await self._prepare(uow, req, own, problems)
        return problems.items

    async def prepare(
        self, uow: UnitOfWork, req: PostingRequest, own: OwnVoucher | None = None, *, digest: bytes | None = None
    ) -> PreparedVoucher:
        """سند آمادهٔ درج، یا همهٔ ایرادها با هم. از این لحظه تا پایان تراکنش، سال، دوره و حساب‌ها ثابت می‌مانند."""
        problems = Problems()
        prepared = await self._prepare(uow, req, own, problems, digest=digest or request_hash(req))
        problems.raise_if_any()
        if prepared is None:
            raise RuntimeError("a voucher without problems must be ready")
        return prepared

    async def post_own(self, uow: UnitOfWork, req: PostingRequest, own: OwnVoucher) -> PostingResult:
        """سندی که خود دفتر کل می‌زند؛ `source_*` درخواست در سند نمی‌نشیند."""
        forbid_assistant_actor(uow)
        return await self.commit(uow, await self.prepare(uow, req, own))

    async def commit(self, uow: UnitOfWork, voucher: PreparedVoucher) -> PostingResult:
        """شماره، سرسند، سطرها، رویداد و ممیزی.

        ردیف شمارنده از گرفتن شماره تا پایان تراکنش قفل است و ثبت‌های هم‌زمان همین سال پشت آن می‌مانند؛ پس هر سنجش و هر
        محاسبه‌ای پیش از آن انجام می‌شود.
        """
        forbid_assistant_actor(uow)
        req, own = voucher.request, voucher.own
        approval_id = await self._approval_of(uow, voucher)
        journal_id = own.journal_id if own is not None else uuid7()
        sourced = own is None or own.keeps_source
        header = {
            "tenant_id": uow.tenant_id,
            "id": journal_id,
            "company_id": req.company_id,
            "fiscal_year_id": voucher.day.fiscal_year_id,
            "period_id": voucher.day.period_id,
            "branch_id": req.branch_id,
            "journal_date": req.journal_date,
            "journal_type": voucher.kind["code"],
            "entry_class": voucher.kind["entry_class"],
            "class_rank": voucher.kind["class_rank"],
            "status": "temporary",
            "description": req.description,
            "source_module": req.source_module,
            "source_doc_type": req.source_doc_type if sourced else None,
            "source_doc_id": req.source_doc_id if sourced else None,
            "source_doc_no": req.source_doc_no if sourced else None,
            "source_event": req.source_event,
            "request_hash": voucher.digest,
            "base_currency": voucher.day.base_currency,
            "line_count": len(voucher.lines),
            "total_debit_base": voucher.total.debit,
            "total_credit_base": voucher.total.credit,
            "memo_debit_base": voucher.total.memo_debit,
            "memo_credit_base": voucher.total.memo_credit,
            "input_amount_unit": req.input_amount_unit,
            "soft_close_override": voucher.soft_close_override,
            "adjusts_journal_id": req.adjusts_journal_id,
            "recurring_journal_id": None if own is None else own.recurring_journal_id,
            "approval_request_id": approval_id,
            "legacy_ref": None if own is None else own.legacy_ref,
            "legacy_permanent_no": None if own is None else own.legacy_permanent_no,
            "posted_by": uow.ctx.principal.user_id,
        }
        write = self._posting.voucher_write(self._posting.voucher_documents(header, voucher.lines))
        lines = tuple(
            PostedLine.model_construct(  # مقدارها از سطر سنجیده‌شده می‌آیند؛ سند ده‌هزارسطری دوباره سنجیده نمی‌شود
                line_no=number_of_line,
                account_id=line.account_id,
                posting_key=line.posting_key,
                posting_rule_id=line.posting_rule_id,
                source_line_ref=line.source_line_ref,
                debit_base=line.debit_base,
                credit_base=line.credit_base,
            )
            for number_of_line, line in enumerate(voucher.lines, start=1)
        )
        number = await self.record(uow, header, write)
        return PostingResult(
            journal_id=journal_id,
            reference_no=number.value,
            reference_text=number.formatted,
            fiscal_year_id=voucher.day.fiscal_year_id,
            period_id=voucher.day.period_id,
            lines=lines,
        )

    async def record(self, uow: UnitOfWork, header: Mapping[str, Any], write: NumberedWrite) -> AllocatedNumber:
        """شماره و درج سندی که سرسندش آماده است، با رویداد و ممیزی.

        ثبت عادی و سندهای پایان سال هر دو از همین‌جا می‌گذرند؛ سطرهای پایان سال را پایگاه داده می‌سازد و به برنامه نمی‌آید.
        """
        forbid_assistant_actor(uow)
        number = await self._number(uow, header["company_id"], header["id"], header["journal_date"], write)
        self._announce_posted(
            uow, dict(header) | {"reference_no": number.value, "reference_text": number.formatted}
        )
        return number

    # ------------------------------------------------------------ برگشت و ابطال

    async def reverse(
        self,
        uow: UnitOfWork,
        journal_id: UUID,
        *,
        on: date,
        caller_module: str,
        source_event: str | None = None,
        description: str | None = None,
        soft_close_override: bool = False,
    ) -> PostingResult:
        """سند معکوس در تاریخ `on`؛ سند اصلی دست نمی‌خورد. تکرار همان برگشت، پاسخ بار اول است.

        `source_event` رویداد سند معکوس است؛ بی آن از رویداد سند اصلی ساخته می‌شود (`reverse` یا `reverse:<رویداد>`). سند
        برگشت خودش برگشت نمی‌خورد: ابطال آن سند اصلی را زنده می‌کند، ولی برگشتِ برگشت نه، و برگشت بعدیِ سند اصلی بی‌اثر می‌شد.
        """
        forbid_assistant_actor(uow)
        original = await self._owned(uow, journal_id, caller_module)
        if original["reversal_of_journal_id"] is not None:
            raise _reversal_refused("is_reversal")
        event_name = source_event or _mirror_event("reverse", original["source_event"])
        taken = await self._claim_mirror(uow, original, event_name)
        # سال پیش از سند قفل می‌شود، همان ترتیب قطعی کردن؛ برعکسش با آن بن‌بست می‌ساخت
        day = await self._posting.day(uow, original["company_id"], on, lock=True)
        original = await self._existing(uow, journal_id, lock="reverse")
        mirror = await self._posting.mirror_of(uow, journal_id)
        if mirror is not None and mirror["reversal_of_journal_id"] == journal_id:
            same = mirror["journal_date"] == on and mirror["source_event"] == event_name
            same = same and (description is None or mirror["description"] == description)
            if not same:
                raise _reversal_refused("already_reversed")
            return await self._result_of(uow, mirror, replayed=True)
        if original["status"] not in {"temporary", "permanent"}:
            raise _reversal_refused("voided")
        if original["entry_class"] != "regular":
            raise _reversal_refused("year_end_voucher")
        if on < original["journal_date"]:
            raise _reversal_refused("before_original")
        if taken is not None:
            raise await self._source_conflict(uow, taken.journal_id)
        kind = await self._posting.journal_type(uow, "reversal")
        day = await self._mirror_day(uow, original, kind, on, day, soft_close_override=soft_close_override)
        if day.base_currency != original["base_currency"]:
            raise _reversal_refused("base_currency")
        reversal_id = uuid7()
        number = await self._number(uow, original["company_id"], reversal_id, on)
        await self._posting.reverse(
            uow,
            journal_id,
            p_reversal_id=reversal_id,
            p_date=on,
            p_reference_no=number.value,
            p_reference_text=number.formatted,
            p_description=description,
            p_source_event=event_name,
            p_soft_close_override=day.period_status == "soft_closed",
            p_number_issued_id=number.number_id,
        )
        event = JournalReversed(
            journal_id=journal_id, reversal_journal_id=reversal_id, reversal_date=on, source_event=event_name
        )
        uow.record_event(event, aggregate_type=DOC_TYPE, aggregate_id=journal_id, company_id=original["company_id"])
        self._audit(uow, "reversed", original, reversal_journal_id=reversal_id, date=on, reference=number.formatted)
        return await self._result_of(uow, await self._existing(uow, reversal_id))

    async def reverse_by_source(
        self,
        uow: UnitOfWork,
        *,
        company_id: UUID,
        source_module: str,
        source_doc_type: str,
        source_doc_id: UUID,
        original_event: str = "post",
        on: date,
        cancel_event: str | None = None,
    ) -> PostingResult:
        """برگشت سند یک سند مبدأ، وقتی ماژول شناسهٔ سند حسابداری را نگه نداشته است.

        یک سند مبدأ می‌تواند چند سند حسابداری با رویدادهای جدا داشته باشد. بی `cancel_event`، برگشت هر کدام رویداد خودش
        را دارد: `cancel` برای رویداد `post` و `cancel:<رویداد>` برای بقیه.
        """
        forbid_assistant_actor(uow)
        found = await self._posting.claim(
            uow, company_id, source_module, source_doc_type, source_doc_id, original_event
        )
        if found is None:
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_NOT_FOUND)
        event = cancel_event or _mirror_event("cancel", original_event)
        return await self.reverse(uow, found.journal_id, on=on, caller_module=source_module, source_event=event)

    async def void(self, uow: UnitOfWork, journal_id: UUID, *, reason: str, caller_module: str) -> PostingResult:
        """ابطال سند موقت: سند آینه با همان تاریخ، و هر دو `voided`. شمارهٔ عطف هر دو می‌ماند، پس دنباله شکاف ندارد."""
        forbid_assistant_actor(uow)
        why = _reason(reason)
        original = await self._owned(uow, journal_id, caller_module)
        day = await self._posting.day(uow, original["company_id"], original["journal_date"], lock=True)
        original = await self._existing(uow, journal_id, lock="void")
        mirror = await self._posting.mirror_of(uow, journal_id)
        if original["status"] == "voided":
            if mirror is not None and original["void_reason"] == why:
                return await self._result_of(uow, mirror, replayed=True)
            raise _void_refused("already_voided")
        if original["status"] != "temporary":
            raise _void_refused("permanent")
        if mirror is not None:
            raise _void_refused("has_reversal")
        kind = {"entry_class": original["entry_class"], "code": "void"}
        allowed = await may_post_soft_closed(uow, original["company_id"])
        day = await self._mirror_day(uow, original, kind, original["journal_date"], day, soft_close_override=allowed)
        void_id = uuid7()
        number = await self._number(uow, original["company_id"], void_id, original["journal_date"])
        await self._posting.void(
            uow,
            journal_id,
            p_void_id=void_id,
            p_reference_no=number.value,
            p_reference_text=number.formatted,
            p_reason=why,
            p_soft_close_override=day.period_status == "soft_closed",
            p_number_issued_id=number.number_id,
        )
        event = JournalVoided(journal_id=journal_id, void_journal_id=void_id)
        uow.record_event(event, aggregate_type=DOC_TYPE, aggregate_id=journal_id, company_id=original["company_id"])
        self._audit(uow, "voided", original, reason=why, void_journal_id=void_id, reference=number.formatted)
        return await self._result_of(uow, await self._existing(uow, void_id))

    async def _claim_mirror(self, uow: UnitOfWork, original: RowMapping, event: str) -> ClaimedSource | None:
        """جای رویداد تازه نزد سند مبدأ، پیش از هر قفل دیگر؛ اگر گرفته باشد خطای خوانا می‌آید، نه نقض یکتایی که کل
        تراکنش ماژول را خراب کند. سند دستی مبدأ بیرونی ندارد."""
        if original["source_doc_id"] is None:
            return None
        return await self._posting.claim(
            uow,
            original["company_id"],
            original["source_module"],
            original["source_doc_type"],
            original["source_doc_id"],
            event,
        )

    # ------------------------------------------------------------ آماده‌سازی

    async def _prepare(
        self,
        uow: UnitOfWork,
        req: PostingRequest,
        own: OwnVoucher | None,
        problems: Problems,
        *,
        digest: bytes | None = None,
    ) -> PreparedVoucher | None:
        """بی `digest` فقط سنجش است: نه قفل می‌گیرد، نه می‌نویسد، و تا جای ممکن همهٔ ایرادها را پیدا می‌کند."""
        dry_run = digest is None
        kind = await self._posting.journal_type(uow, own.journal_type if own is not None else req.journal_type)
        _check_origin(req, own, kind, problems)
        day = await self._posting.day(uow, req.company_id, req.journal_date, lock=not dry_run)
        if day is None:
            problems.add("/journal_date", ErrorCode.LEDGER_FISCAL_YEAR_NOT_FOUND_FOR_DATE, date=req.journal_date)
            return None
        override = await self._override(uow, req, day)
        for code in _state_problems(kind, day, req.journal_date, req.source_module, soft_close_override=override):
            problems.add("/journal_date", code)
        if problems and not dry_run:
            return None  # تاریخ نادرست با هیچ سطری درست نمی‌شود
        if req.adjusts_journal_id is not None and not await self._posting.company_has(
            uow, req.company_id, req.adjusts_journal_id, lock=not dry_run
        ):
            problems.add("/adjusts_journal_id", ErrorCode.REFERENCE_NOT_FOUND)
        context = VoucherContext(
            company_id=req.company_id,
            on=req.journal_date,
            kind=kind,
            source_module=req.source_module,
            base_currency=day.base_currency,
            minor_unit=day.minor_unit,
            rounding_mode=day.fx_rounding_mode,
            default_rate_type_id=day.default_rate_type_id,
            branch_id=req.branch_id,
            attributes=req.attributes,
            dry_run=dry_run,
        )
        resolver = LineResolver(uow, context, problems)
        lines = await resolver.resolve(req.lines)
        if len(lines) < len(req.lines):  # تراز سندی که سطرش حل نشده معنی ندارد
            return None
        total = await self._balance(req, context, resolver, lines, problems)
        if total is None or problems or digest is None:
            return None
        if req.aggregate_identical_lines:  # پس از تراز، پس نه جمع سند را عوض می‌کند و نه سهم گرد کردن سطرهای ارزی را
            lines = aggregate(lines, day.minor_unit, day.fx_rounding_mode)
        overridden = override and day.period_status == "soft_closed"
        return PreparedVoucher(req, kind, day, tuple(lines), total, overridden, digest, own)

    @staticmethod
    async def _balance(
        req: PostingRequest,
        context: VoucherContext,
        resolver: LineResolver,
        lines: list[VoucherLine],
        problems: Problems,
    ) -> Balance | None:
        """تراز سند؛ اگر اختلاف فقط از گرد کردن ارز است، سطر آن با نگاشت `ledger.rounding` به `lines` افزوده می‌شود."""
        total = balance_of(lines)
        if total.memo_debit != total.memo_credit:
            problems.add(
                "/lines",
                ErrorCode.LEDGER_JOURNAL_MEMO_UNBALANCED,
                debit=total.memo_debit,
                credit=total.memo_credit,
            )
        currencies = {line.currency for line in lines}
        # تعدیل تسعیر مبلغ معامله ندارد و سندش به ارز خودش تراز نمی‌شود
        plain = all(line.kind == "normal" for line in lines)
        if plain and len(currencies) == 1 and currencies != {context.base_currency}:
            foreign = balance_of(_in_own_currency(lines))
            if foreign.debit != foreign.credit:
                problems.add(
                    "/lines",
                    ErrorCode.LEDGER_JOURNAL_TXN_UNBALANCED,
                    currency=currencies.pop(),
                    debit=foreign.debit,
                    credit=foreign.credit,
                )
                return None
        if total.debit != total.credit:
            missing = None
            if req.rounding == "to_rounding_account":
                missing = rounding_difference(lines, total, context.base_currency, context.minor_unit)
            if missing is None:
                problems.add("/lines", ErrorCode.LEDGER_JOURNAL_UNBALANCED, debit=total.debit, credit=total.credit)
                return None
            side, amount = missing
            line = PostingLine(account=AccountRef(posting_key=ROUNDING_KEY), side=side, amount=amount)
            lines.extend(await resolver.rounding(line))
            total = balance_of(lines)
        if not total.debit or not fits_amount(total.debit):
            reason = "too_large" if total.debit else "zero"
            problems.add("/lines", ErrorCode.LEDGER_JOURNAL_LINE_AMOUNT_INVALID, line=0, reason=reason)
            return None
        return total

    async def _override(self, uow: UnitOfWork, req: PostingRequest, day: DayRow) -> bool:
        """ثبت در دورهٔ نیمه‌بسته فقط با خواست صریح و مجوز جدا؛ درخواست بی‌مجوز ۴۰۳ است، نه بی‌اثر."""
        if day.period_status != "soft_closed" or not req.soft_close_override:
            return req.soft_close_override
        await require_soft_closed(uow, req.company_id)
        return True

    async def _mirror_day(
        self,
        uow: UnitOfWork,
        original: RowMapping,
        kind: Mapping[Any, Any],
        on: date,
        day: DayRow | None,
        *,
        soft_close_override: bool,
    ) -> DayRow:
        """سال و دورهٔ قفل‌شدهٔ سند آینه، با همان شرط‌های یک ثبت عادی."""
        if day is None:
            raise ProblemError(ErrorCode.LEDGER_FISCAL_YEAR_NOT_FOUND_FOR_DATE, params={"date": on})
        if soft_close_override and day.period_status == "soft_closed":
            await require_soft_closed(uow, original["company_id"])
        module = original["source_module"]
        for code in _state_problems(kind, day, on, module, soft_close_override=soft_close_override):
            raise ProblemError(code)
        return day

    # ------------------------------------------------------------ درون سرویس

    @staticmethod
    async def _approval_of(uow: UnitOfWork, voucher: PreparedVoucher) -> UUID | None:
        """سند با منشأ دستی فقط با دروازهٔ تأیید ثبت می‌شود، از هر راهی که آمده باشد: صفحه، کلید API، فایل، رونوشت."""
        if voucher.kind["origin"] != "manual":
            return voucher.request.approval_request_id
        if voucher.own is None or voucher.own.approval is None:
            raise RuntimeError("a manual voucher needs its approval gate")
        return await voucher.own.approval.approved(uow, voucher)

    async def _number(
        self, uow: UnitOfWork, company_id: UUID, journal_id: UUID, on: date, write: NumberedWrite | None = None
    ) -> AllocatedNumber:
        """شمارهٔ عطف: بی‌فاصله در هر سال مالی شرکت (INV-LED-40). شعبه سری جدا ندارد، چون شماره در کل شرکت یکتاست."""
        return await self._numbers.allocate(
            uow, company_id=company_id, doc_type=DOC_TYPE, doc_id=journal_id, doc_date=on, write=write
        )

    async def _existing(self, uow: UnitOfWork, journal_id: UUID, lock: str | None = None) -> RowMapping:
        row = await self._posting.journal(uow, journal_id, lock=lock)
        if row is None:
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_NOT_FOUND)
        return row

    async def _owned(self, uow: UnitOfWork, journal_id: UUID, caller_module: str) -> RowMapping:
        """سند را فقط ماژولی که ساخته است باطل می‌کند یا برمی‌گرداند؛ وگرنه فاکتور «ثبت‌شده» بی سند می‌ماند.

        هنوز قفل نشده است: فقط ستون‌هایی که هرگز عوض نمی‌شوند از این خواندن معتبرند (شرکت، تاریخ، مبدأ).
        """
        row = await self._existing(uow, journal_id)
        if row["source_module"] != caller_module:
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_REVERSE_VIA_SOURCE, params={"module": row["source_module"]})
        return row

    async def _replayed(self, uow: UnitOfWork, journal_id: UUID, *, same: bool) -> PostingResult:
        if not same:
            raise await self._source_conflict(uow, journal_id)
        return await self._result_of(uow, await self._existing(uow, journal_id), replayed=True)

    async def _source_conflict(self, uow: UnitOfWork, journal_id: UUID) -> ProblemError:
        """۴۰۹ با شمارهٔ عطف سندی که جای این مبدأ و رویداد را گرفته است."""
        row = await self._existing(uow, journal_id)
        return ProblemError(ErrorCode.LEDGER_POSTING_SOURCE_CONFLICT, params={"reference": row["reference_text"]})

    async def _result_of(self, uow: UnitOfWork, row: RowMapping, *, replayed: bool = False) -> PostingResult:
        lines = await self._posting.posted_lines(uow, row["id"])
        mirror = await self._posting.mirror_of(uow, row["id"]) if replayed else None
        reversed_by = mirror["id"] if mirror is not None and mirror["reversal_of_journal_id"] == row["id"] else None
        return PostingResult(
            journal_id=row["id"],
            reference_no=row["reference_no"],
            reference_text=row["reference_text"],
            fiscal_year_id=row["fiscal_year_id"],
            period_id=row["period_id"],
            status=row["status"],
            replayed=replayed,
            reversed_by_journal_id=reversed_by,
            lines=tuple(PostedLine(**line) for line in lines),
        )

    def _announce_posted(self, uow: UnitOfWork, header: Mapping[str, Any]) -> None:
        event = JournalPosted(
            journal_id=header["id"],
            company_id=header["company_id"],
            fiscal_year_id=header["fiscal_year_id"],
            journal_date=header["journal_date"],
            journal_type=header["journal_type"],
            source_module=header["source_module"],
            source_doc_type=header["source_doc_type"],
            source_doc_id=header["source_doc_id"],
            source_doc_no=header["source_doc_no"],
            source_event=header["source_event"],
            reference_no=header["reference_no"],
            total_debit_base=decimal_text(header["total_debit_base"]),
            line_count=header["line_count"],
        )
        uow.record_event(event, aggregate_type=DOC_TYPE, aggregate_id=header["id"], company_id=header["company_id"])
        self._audit(
            uow,
            "posted",
            header,
            date=header["journal_date"],
            type=header["journal_type"],
            reference=header["reference_text"],
            total=header["total_debit_base"],
            lines=header["line_count"],
            source=header["source_doc_type"],
            source_id=header["source_doc_id"],
            soft_close_override=header["soft_close_override"],
        )

    @staticmethod
    def _audit(
        uow: UnitOfWork, what: str, row: Mapping[Any, Any], *, reason: str | None = None, **details: Any
    ) -> None:
        uow.record_audit(
            AuditEntry(
                action=f"{DOC_TYPE}.{what}",
                resource_type=DOC_TYPE,
                resource_id=row["id"],
                company_id=row["company_id"],
                branch_id=row["branch_id"],
                reason=reason,
                details={name: value for name, value in details.items() if value is not None},
            )
        )


def _reason(value: str) -> str:
    try:
        return reason_text(value)
    except ValueError:
        raise ProblemError(ErrorCode.LEDGER_REQUEST_REASON_REQUIRED) from None


def _mirror_event(verb: str, original_event: str) -> str:
    """رویداد پیش‌فرض سند معکوس، جدا برای هر رویداد سند اصلی."""
    return verb if original_event == "post" else f"{verb}:{original_event}"[:MAX_EVENT]


def _reversal_refused(reason: str) -> ProblemError:
    return ProblemError(ErrorCode.LEDGER_JOURNAL_REVERSAL_NOT_ALLOWED, params={"reason": reason})


def _void_refused(reason: str) -> ProblemError:
    return ProblemError(ErrorCode.LEDGER_JOURNAL_VOID_NOT_ALLOWED, params={"reason": reason})


def _in_own_currency(lines: list[VoucherLine]) -> list[VoucherLine]:
    """همان سطرها با مبلغ معامله به‌جای مبلغ پایه، برای سنجش تراز به ارز خود سند."""
    return [replace(line, base=line.txn) for line in lines]


def _check_origin(req: PostingRequest, own: OwnVoucher | None, kind: Mapping[Any, Any], problems: Problems) -> None:
    """منشأ سند با نوعش می‌خواند (INV-LED-27) و سند ورودی واحد مبلغ دارد (INV-LED-41)."""
    origin = kind["origin"]
    if own is None:
        wrong = (origin == "module" and req.source_module == OWN) or (origin == "system" and req.source_module != OWN)
    else:
        wrong = req.source_module != OWN
    if wrong:
        problems.add("/source_module", ErrorCode.VALIDATION_INVALID)
    if kind["requires_input_unit"] and req.input_amount_unit is None:
        problems.add("/input_amount_unit", ErrorCode.LEDGER_IMPORT_AMOUNT_UNIT_REQUIRED)


def _state_problems(
    kind: Mapping[Any, Any], day: DayRow, on: date, module: str, *, soft_close_override: bool
) -> list[ErrorCode]:
    """همان شرط‌های `journal_before_insert` به همان ترتیب: بُرش قطعی، وضعیت سال و دوره برای کلاس سند، قفل ماژول."""
    found: list[ErrorCode] = []
    if day.finalized_through is not None and on <= day.finalized_through:
        found.append(ErrorCode.LEDGER_PERIOD_FINALIZED)
    match kind["entry_class"]:
        case "closing":
            ready = day.year_status == "closing" and on == day.end_date and day.period_status != "locked"
        case "opening":
            ready = day.year_status == "open" and on == day.start_date and day.period_status != "locked"
            if kind["code"] == "opening_import":
                ready = ready and day.previous_year_id is None and day.opening_state == "pending"
        case _:
            ready = day.year_status == "open"
            if ready and day.period_status in {"closed", "locked"}:
                found.append(ErrorCode.LEDGER_PERIOD_CLOSED)
            elif ready and day.period_status == "soft_closed" and not soft_close_override:
                found.append(ErrorCode.LEDGER_PERIOD_SOFT_CLOSED)
    if not ready:
        found.append(ErrorCode.LEDGER_FISCAL_YEAR_STATE)
    if kind["entry_class"] != "closing" and module in day.locked_modules:
        found.append(ErrorCode.LEDGER_PERIOD_MODULE_LOCKED)
    return found[:1]
