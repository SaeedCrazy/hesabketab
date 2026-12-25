"""سال و دورهٔ مالی، بستن و باز کردن دوره و قفل ماژولی (۰۳ §۵-۵؛ INV-LED-17، ۱۸، ۲۰، ۴۷).

بستن دوره و قفل ماژولی منتظر ثبت‌های در جریان همان دوره می‌ماند و ثبت بعدی نتیجه را می‌بیند. تاریخچهٔ هر تغییر را
پایگاه داده خودش می‌نویسد. مجوز را فراخوان سنجیده است (`api/access.py`).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Annotated, Any, Final, Literal, Protocol, Self
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BeforeValidator, Field, StrictBool
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.contracts.events.ledger import PeriodModuleLocked, PeriodModuleUnlocked, PeriodStatusChanged
from hesabketab.core.api import ApprovalRequestOut, ApprovalService, ApprovalSubject, content_fingerprint
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.installed import installed_modules
from hesabketab.kernel.ports import FiscalYearRef, Port, declare_port
from hesabketab.kernel.text import to_persian_digits
from hesabketab.ledger.api.access import audited, changed_values, forbid_assistant_actor, refused, same_version
from hesabketab.ledger.domain.calendar import (
    EARLIEST,
    LATEST,
    MAX_PERIODS,
    MAX_YEAR_DAYS,
    PeriodPlan,
    PeriodScheme,
    PeriodStatus,
    Transition,
    jalali_year,
    partition_problem,
    split_periods,
    transition,
)
from hesabketab.ledger.domain.fields import Name, Reason, YearCode
from hesabketab.ledger.domain.words import code_text, one_line, reason_text
from hesabketab.ledger.infra.calendar import CalendarRepository
from hesabketab.ledger.infra.company import CompanyLock, base_currency_of, lock_company

__all__ = [
    "PERIOD_APPROVAL_SUBJECT",
    "CloseBlocker",
    "FiscalCalendarService",
    "FiscalPeriodIn",
    "FiscalPeriodOut",
    "FiscalYearIn",
    "FiscalYearOut",
    "FiscalYearPatch",
    "FiscalYearQuery",
    "FiscalYearSummary",
    "ModuleLockIn",
    "ModuleLockOut",
    "PeriodCloseHook",
    "PeriodEventOut",
    "PeriodStatusIn",
    "PeriodUnlockApproval",
    "UnlockRequestIn",
    "UnlockRequestOut",
    "period_close_hook",
]

PERIOD_APPROVAL_SUBJECT: Final = "ledger.fiscal_period"
# نشانی درخواست تأیید ۲۰۰ نویسه جا دارد و تأییدکننده باید همهٔ دلیل را بخواند، نه نیمی از آن را
MAX_UNLOCK_REASON: Final = 100
_SHOWN_NAME: Final = 40
YearStatus = Literal["open", "closing", "closed", "locked"]
OpeningState = Literal["pending", "posted", "not_required"]
BooksCode = Annotated[
    str, BeforeValidator(code_text), Field(min_length=3, max_length=60), AfterValidator(one_line)
]  # کد رهگیری پلمپ دفاتر


# ---------------------------------------------------------------- قلاب بستن دوره


class CloseBlocker(Dto):
    """کاری که در یک دوره ناتمام مانده است؛ مثلاً سه شیفت صندوق که بسته نشده."""

    module: str
    code: str = Field(description="Machine code of the reason, e.g. `pos.open_shift`.")
    count: int = Field(ge=1)
    ref: str | None = Field(default=None, max_length=200, description="A sample the user can recognise.")
    link: str | None = Field(default=None, max_length=300)


class PeriodCloseHook(Protocol):
    """ماژولی که سند ناتمام دارد این را با `provides={"period_close_hook": ...}` می‌بندد. فقط می‌خواند."""

    module: str

    async def blockers(
        self, uow: UnitOfWork, company_id: UUID, period_from: date, period_to: date
    ) -> list[CloseBlocker]: ...


period_close_hook: Port[PeriodCloseHook] = declare_port("period_close_hook", key="module")


# ---------------------------------------------------------------- ورودی و خروجی


class FiscalPeriodIn(Dto):
    name: Name
    start_date: IsoDate
    end_date: IsoDate


class FiscalYearIn(Dto):
    code: YearCode
    name: Name | None = Field(default=None, description="Made from the code when omitted.")
    start_date: IsoDate
    end_date: IsoDate
    scheme: PeriodScheme = Field(
        default="jalali_month",
        description="Periods on Jalali month or season borders; the first and the last may be shorter.",
    )
    periods: list[FiscalPeriodIn] | None = Field(
        default=None, max_length=MAX_PERIODS, description="Only with `custom`: the whole year, without a gap."
    )


class FiscalYearPatch(Dto):
    books_registration_code: BooksCode | None = Field(
        description="Tracking code of the official books; null clears it."
    )


class ModuleLockOut(Dto):
    module: str
    reason: str
    locked_by: UUID | None
    locked_at: AwareDatetime


class FiscalPeriodOut(Dto):
    id: UUID
    company_id: UUID
    fiscal_year_id: UUID
    period_no: int
    name: str
    start_date: IsoDate
    end_date: IsoDate
    status: PeriodStatus
    status_reason: str | None
    status_changed_at: AwareDatetime | None
    module_locks: list[ModuleLockOut]
    row_version: int


class FiscalYearSummary(Dto):
    id: UUID
    company_id: UUID
    code: str
    name: str
    start_date: IsoDate
    end_date: IsoDate
    status: YearStatus
    base_currency: str
    previous_year_id: UUID | None
    opening_state: OpeningState
    finalized_through: IsoDate | None
    books_registration_code: str | None
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class FiscalYearOut(FiscalYearSummary):
    periods: list[FiscalPeriodOut]


class PeriodStatusIn(Dto):
    to: PeriodStatus
    reason: Reason | None = Field(
        default=None,
        description="Required to reopen and to override blockers. Unlocking keeps the reason that was approved.",
    )
    approval_request_id: UUID | None = Field(default=None, description="Approved request; required to unlock.")
    override_blockers: StrictBool = Field(
        default=False, description="Close although modules report unfinished work. The reason is kept in the audit log."
    )


class ModuleLockIn(Dto):
    reason: Reason
    override_blockers: StrictBool = False


class UnlockRequestIn(Dto):
    reason: Annotated[Reason, Field(max_length=MAX_UNLOCK_REASON)] = Field(
        description="The approver reads it, and it is what the history of the period keeps."
    )


class UnlockRequestOut(Dto):
    period_id: UUID
    approval_request_id: UUID


class PeriodEventOut(Dto):
    from_status: PeriodStatus
    to_status: PeriodStatus
    reason: str | None
    approval_ref: UUID | None
    actor_user_id: UUID | None
    occurred_at: AwareDatetime

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


# ---------------------------------------------------------------- سرویس‌ها


class FiscalYearQuery:
    """درگاه `fiscal_year_lookup`: سال مالی یک تاریخ، برای شماره‌گذاری و هر ماژولی که سند تاریخ‌دار دارد."""

    def __init__(self) -> None:
        self._calendar = CalendarRepository()

    async def for_date(self, uow: UnitOfWork, company_id: UUID, d: date) -> FiscalYearRef | None:
        row = await self._calendar.year_of_date(uow, company_id, d)
        if row is None:
            return None
        return FiscalYearRef(
            id=row["id"],
            company_id=row["company_id"],
            code=row["code"],
            name=row["name"],
            start_date=row["start_date"],
            end_date=row["end_date"],
            base_currency=row["base_currency"],
        )


class PeriodUnlockApproval:
    """گیرندهٔ نتیجهٔ درخواست بازکردن دورهٔ قفل‌شده.

    تأیید خودش قفل را باز نمی‌کند: مدیری که مجوز `ledger.period.unlock` دارد آن را با همین تأیید باز می‌کند، پس هیچ دوره‌ای
    بی‌خبر و در نبود او باز نمی‌شود. خبر نتیجه را `core` به درخواست‌دهنده می‌دهد.
    """

    subject_type = PERIOD_APPROVAL_SUBJECT

    async def on_decided(self, uow: UnitOfWork, request: ApprovalRequestOut) -> None:
        return None


class FiscalCalendarService:
    def __init__(self) -> None:
        self._calendar = CalendarRepository()
        self._approvals = ApprovalService()

    # ------------------------------------------------------------ خواندن

    async def get_year(self, uow: UnitOfWork, fiscal_year_id: UUID) -> FiscalYearOut:
        row = await self._year(uow, fiscal_year_id)
        periods = await self._calendar.periods(uow, [fiscal_year_id])
        return FiscalYearOut(
            **FiscalYearSummary.from_row(row).model_dump(), periods=await self._periods_out(uow, periods)
        )

    async def get_period(self, uow: UnitOfWork, period_id: UUID) -> FiscalPeriodOut:
        return (await self._periods_out(uow, [await self._period(uow, period_id)]))[0]

    # ------------------------------------------------------------ سال

    async def create_year(
        self,
        uow: UnitOfWork,
        company_id: UUID,
        *,
        code: str,
        start: date,
        end: date,
        scheme: PeriodScheme,
        custom_periods: Sequence[PeriodPlan] | None = None,
        name: str | None = None,
    ) -> UUID:
        """سال تازه با همهٔ دوره‌هایش، فردای پایان سال قبلی. نخستین سال شرکت هر روزی می‌تواند شروع شود."""
        forbid_assistant_actor(uow)
        await lock_company(uow, company_id, CompanyLock.CALENDAR)
        if await base_currency_of(uow, company_id) is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        if not EARLIEST <= start <= LATEST:
            raise refused("/start_date", ErrorCode.VALIDATION_RANGE)
        if not 1 <= (end - start).days + 1 <= MAX_YEAR_DAYS or end > LATEST:
            raise refused("/end_date", ErrorCode.VALIDATION_RANGE)
        previous = await self._calendar.last_year(uow, company_id)
        if previous is not None and start != (expected := date.fromordinal(previous["end_date"].toordinal() + 1)):
            raise ProblemError(ErrorCode.LEDGER_FISCAL_YEAR_NOT_CONTINUOUS, params={"expected_start": expected})
        plans = self._plans(start, end, scheme, custom_periods)
        values = {
            "company_id": company_id,
            "code": code,
            "name": name or f"سال مالی {to_persian_digits(code)}",
            "start_date": start,
            "end_date": end,  # ارز پایه را تریگر از شرکت می‌گذارد، پشت قفل ردیف شرکت (INV-LED-47)
            "previous_year_id": previous["id"] if previous else None,
        }
        year = await self._calendar.insert_year(uow, values)
        periods = [
            {
                "company_id": company_id,
                "fiscal_year_id": year["id"],
                "period_no": number,
                "name": plan.name,
                "start_date": plan.start,
                "end_date": plan.end,
            }
            for number, plan in enumerate(plans, start=1)
        ]
        await self._calendar.insert_periods(uow, periods)
        audited(
            uow, "ledger.fiscal_year.created", year["id"], company_id,
            code=code, start_date=start, end_date=end, scheme=scheme, periods=len(plans),
        )  # fmt: skip
        year_id: UUID = year["id"]
        return year_id

    async def create_first_year(self, uow: UnitOfWork, company_id: UUID, jy: int) -> UUID:
        """سال کامل شمسی برای شرکتی که تازه ساخته شده است."""
        start, end = jalali_year(jy)
        return await self.create_year(uow, company_id, code=str(jy), start=start, end=end, scheme="jalali_month")

    async def set_books_registration_code(
        self, uow: UnitOfWork, fiscal_year_id: UUID, code: str | None, *, row_version: int | None = None
    ) -> None:
        """کد رهگیری پلمپ دفاتر. پس از رسید ارسال دفاتر الکترونیکی ثابت است."""
        forbid_assistant_actor(uow)
        before = await self._year(uow, fiscal_year_id)
        if row_version is not None:
            same_version(before, row_version)
        changed = changed_values(before, {"books_registration_code": code})
        if not changed:
            return
        await self._calendar.update_year(uow, fiscal_year_id, changed, before["row_version"])
        changes = {"books_registration_code": (before["books_registration_code"], code)}
        audited(uow, "ledger.fiscal_year.updated", fiscal_year_id, before["company_id"], changes=changes)

    async def reset_opening(self, uow: UnitOfWork, fiscal_year_id: UUID, reason: str) -> None:
        """پس از ابطال همهٔ تکه‌های افتتاحیه، سال دوباره منتظر افتتاحیه می‌شود (۰۸ CR-MG03)."""
        forbid_assistant_actor(uow)
        why = self._reason(reason)
        year = await self._year(uow, fiscal_year_id)
        await lock_company(uow, year["company_id"], CompanyLock.CALENDAR)
        year = await self._year(uow, fiscal_year_id)
        if year["opening_state"] == "pending":
            raise ProblemError(ErrorCode.LEDGER_FISCAL_YEAR_TRANSITION_NOT_ALLOWED)
        async with uow.savepoint():  # نگهبان پایگاه داده سند افتتاحیهٔ باطل‌نشده و تاریخ قطعی را می‌سنجد
            await self._calendar.set_year(uow, fiscal_year_id, {"opening_state": "pending"})
        changes = {"opening_state": (year["opening_state"], "pending")}
        audited(
            uow, "ledger.fiscal_year.opening_reset", fiscal_year_id, year["company_id"], changes=changes, reason=why
        )

    # ------------------------------------------------------------ دوره

    async def requirement(self, uow: UnitOfWork, period_id: UUID, to: PeriodStatus) -> Transition:
        """شرط‌های بردن این دوره به `to`؛ مجوز درست را مسیر HTTP از همین می‌گیرد."""
        return self._transition((await self._period(uow, period_id))["status"], to)

    async def set_period_status(
        self,
        uow: UnitOfWork,
        period_id: UUID,
        to: PeriodStatus,
        *,
        reason: str | None,
        approval_request_id: UUID | None = None,
        override_blockers: bool = False,
    ) -> None:
        forbid_assistant_actor(uow)
        period = await self._period(uow, period_id)
        await lock_company(uow, period["company_id"], CompanyLock.CALENDAR)
        period = await self._period(uow, period_id)
        step = self._transition(period["status"], to)
        why = self._reason(reason) if reason is not None or step.needs_reason else None
        year = await self._year(uow, period["fiscal_year_id"])
        await self._check_neighbours(uow, period, year, to)
        ignored: list[CloseBlocker] = []
        if step.asks_hooks:
            ignored = await self._blockers(uow, period, why, override=override_blockers)
        approval_ref = None
        if step.needs_approval:
            approval_ref, approved = await self._approved(uow, approval_request_id, period, year)
            if why not in {None, approved}:  # تأییدکننده دلیل دیگری خوانده است
                raise refused("/reason", ErrorCode.VALIDATION_INVALID)
            why = approved
        await self._calendar.set_period_status(uow, period_id, to, why, approval_ref)
        event = PeriodStatusChanged(
            period_id=period_id, from_status=period["status"], to_status=to, approval_ref=approval_ref
        )
        uow.record_event(
            event, aggregate_type="ledger.fiscal_period", aggregate_id=period_id, company_id=period["company_id"]
        )
        details: dict[str, Any] = {"ignored_blockers": [b.model_dump() for b in ignored]} if ignored else {}
        if approval_ref is not None:
            details["approval_ref"] = approval_ref
        audited(
            uow, "ledger.fiscal_period.status_changed", period_id, period["company_id"],
            changes={"status": (period["status"], to)}, reason=why, **details,
        )  # fmt: skip

    async def request_unlock(self, uow: UnitOfWork, period_id: UUID, reason: str) -> UUID:
        """درخواست تأیید برای بازکردن دورهٔ قفل‌شده. تأیید قفل پیشین به کار قفل تازه نمی‌آید."""
        forbid_assistant_actor(uow)
        why = self._reason(reason)
        if len(why) > MAX_UNLOCK_REASON:
            raise refused("/reason", ErrorCode.VALIDATION_TOO_LONG)
        period = await self._period(uow, period_id)
        await lock_company(uow, period["company_id"], CompanyLock.CALENDAR)
        period = await self._period(uow, period_id)
        if not self._transition(period["status"], "closed").needs_approval:
            raise self._not_allowed("not_locked")
        year = await self._year(uow, period["fiscal_year_id"])
        request_id = await self._approvals.request(uow, self._subject(period, year, why))
        audited(
            uow, "ledger.fiscal_period.unlock_requested", period_id, period["company_id"],
            reason=why, approval_request_id=request_id,
        )  # fmt: skip
        return request_id

    # ------------------------------------------------------------ قفل ماژولی

    async def lock_module(
        self, uow: UnitOfWork, period_id: UUID, module: str, reason: str, *, override_blockers: bool = False
    ) -> None:
        """ثبت این ماژول در این دوره بسته می‌شود؛ مثلاً پس از فرستادن اظهارنامهٔ فصل. اول قفل، سپس خواندن ارقام."""
        forbid_assistant_actor(uow)
        why = self._reason(reason)
        period = await self._period(uow, period_id)
        if module not in installed_modules().names:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        await lock_company(uow, period["company_id"], CompanyLock.CALENDAR)
        ignored = await self._blockers(uow, period, why, override=override_blockers)
        if not await self._calendar.lock_module(uow, period_id, module, why):
            return
        event = PeriodModuleLocked(period_id=period_id, module=module)
        uow.record_event(
            event, aggregate_type="ledger.fiscal_period", aggregate_id=period_id, company_id=period["company_id"]
        )
        details: dict[str, Any] = {"ignored_blockers": [b.model_dump() for b in ignored]} if ignored else {}
        audited(
            uow, "ledger.fiscal_period.module_locked", period_id, period["company_id"],
            reason=why, module=module, **details,
        )  # fmt: skip

    async def unlock_module(self, uow: UnitOfWork, period_id: UUID, module: str, reason: str) -> None:
        forbid_assistant_actor(uow)
        why = self._reason(reason)
        period = await self._period(uow, period_id)
        await lock_company(uow, period["company_id"], CompanyLock.CALENDAR)
        if not await self._calendar.unlock_module(uow, period_id, module):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        event = PeriodModuleUnlocked(period_id=period_id, module=module)
        uow.record_event(
            event, aggregate_type="ledger.fiscal_period", aggregate_id=period_id, company_id=period["company_id"]
        )
        audited(uow, "ledger.fiscal_period.module_unlocked", period_id, period["company_id"], reason=why, module=module)

    # ------------------------------------------------------------ درون سرویس

    async def _year(self, uow: UnitOfWork, fiscal_year_id: UUID) -> RowMapping:
        row = await self._calendar.year(uow, fiscal_year_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    async def _period(self, uow: UnitOfWork, period_id: UUID) -> RowMapping:
        row = await self._calendar.period(uow, period_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    async def _periods_out(self, uow: UnitOfWork, periods: Sequence[RowMapping]) -> list[FiscalPeriodOut]:
        locks: dict[UUID, list[ModuleLockOut]] = defaultdict(list)
        for lock in await self._calendar.module_locks(uow, [period["id"] for period in periods]):
            locks[lock["period_id"]].append(ModuleLockOut(**{n: lock[n] for n in ModuleLockOut.model_fields}))
        names = [name for name in FiscalPeriodOut.model_fields if name != "module_locks"]
        return [FiscalPeriodOut(**{n: p[n] for n in names}, module_locks=locks[p["id"]]) for p in periods]

    @staticmethod
    def _plans(
        start: date, end: date, scheme: PeriodScheme, custom: Sequence[PeriodPlan] | None
    ) -> Sequence[PeriodPlan]:
        if scheme != "custom":
            if custom:
                raise refused("/periods", ErrorCode.VALIDATION_INVALID)
            return split_periods(start, end, scheme)
        if not custom:
            raise refused("/periods", ErrorCode.VALIDATION_MISSING)
        if len(custom) > MAX_PERIODS:
            raise refused("/periods", ErrorCode.VALIDATION_TOO_LONG)
        if (wrong := partition_problem(custom, start, end)) is not None:
            code = ErrorCode.LEDGER_FISCAL_YEAR_PERIODS_INVALID
            raise ProblemError(code, errors=[FieldError(pointer=f"/periods/{wrong}", code=code)])
        return custom

    def _transition(self, source: PeriodStatus, to: PeriodStatus) -> Transition:
        step = transition(source, to)
        if step is None:
            raise self._not_allowed("already" if source == to else "not_in_order")
        return step

    async def _check_neighbours(self, uow: UnitOfWork, period: RowMapping, year: RowMapping, to: PeriodStatus) -> None:
        """شرط‌های سال و دوره‌های دیگر؛ همان نگهبان پایگاه داده، ولی با علتی که صفحه نشان می‌دهد."""
        source = period["status"]
        through = year["finalized_through"]
        finalized = through is not None and through >= period["end_date"]
        if to == "closed" and source != "locked":
            siblings = await self._calendar.periods(uow, [year["id"]])
            if any(p["period_no"] < period["period_no"] and p["status"] not in {"closed", "locked"} for p in siblings):
                raise self._not_allowed("earlier_period_open")
        elif to == "locked" and not finalized:
            raise self._not_allowed("not_finalized")
        elif source == "locked" and year["status"] == "locked":
            raise self._not_allowed("year_locked")
        elif to == "open" or (source == "closed" and to == "soft_closed"):
            if year["status"] != "open":
                raise self._not_allowed("year_not_open")
            if source == "closed" and finalized:
                raise self._not_allowed("finalized")

    async def _blockers(
        self, uow: UnitOfWork, period: RowMapping, reason: str | None, *, override: bool
    ) -> list[CloseBlocker]:
        """موانعی که کاربر آگاهانه از آن‌ها گذشته است؛ بی `override` و دلیل، خطا."""
        found: list[CloseBlocker] = []
        for name in sorted(installed_modules().names):
            hook = period_close_hook.bound(name)
            if hook is not None:
                found += await hook.blockers(uow, period["company_id"], period["start_date"], period["end_date"])
        if found and not override:
            listed = [blocker.model_dump() for blocker in found]
            raise ProblemError(ErrorCode.LEDGER_PERIOD_CLOSE_BLOCKED, params={"blockers": listed})
        if found and reason is None:
            raise ProblemError(ErrorCode.LEDGER_REQUEST_REASON_REQUIRED)
        return found

    async def _approved(
        self, uow: UnitOfWork, request_id: UUID | None, period: RowMapping, year: RowMapping
    ) -> tuple[UUID, str]:
        """(درخواست تأییدشدهٔ همین قفل، دلیلی که تأییدکننده خوانده و پذیرفته است)."""
        if request_id is None:
            raise ProblemError(ErrorCode.APPROVAL_REQUIRED)
        try:
            shown = (await self._approvals.notice(uow, request_id)).subject_ref
        except ProblemError as exc:
            if exc.code is ErrorCode.RESOURCE_NOT_FOUND:
                raise ProblemError(ErrorCode.APPROVAL_REQUIRED) from exc
            raise
        why = shown.removeprefix(self._asked(period, year))  # اگر متن دیگری باشد اثرانگشت نمی‌خواند
        if await self._approvals.require_approved(uow, self._subject(period, year, why)) != request_id:
            raise ProblemError(ErrorCode.APPROVAL_REQUIRED)
        return request_id, why

    @staticmethod
    def _asked(period: RowMapping, year: RowMapping) -> str:
        return f"باز کردن دورهٔ قفل‌شدهٔ «{period['name'][:_SHOWN_NAME]}»، سال {year['code']}؛ دلیل: "

    @classmethod
    def _subject(cls, period: RowMapping, year: RowMapping, why: str) -> ApprovalSubject:
        content = {
            "period_id": str(period["id"]),
            "from": period["status"],
            "to": "closed",
            "locked_at": period["status_changed_at"].isoformat() if period["status_changed_at"] else None,
            "reason": why,
        }
        return ApprovalSubject(
            subject_type=PERIOD_APPROVAL_SUBJECT,
            subject_id=period["id"],
            subject_ref=cls._asked(period, year) + why,
            company_id=period["company_id"],
            fingerprint=content_fingerprint(content),
        )

    @staticmethod
    def _reason(reason: str | None) -> str:
        try:
            return reason_text(reason or "")
        except ValueError:
            raise ProblemError(ErrorCode.LEDGER_REQUEST_REASON_REQUIRED) from None

    @staticmethod
    def _not_allowed(reason: str) -> ProblemError:
        return ProblemError(ErrorCode.LEDGER_PERIOD_TRANSITION_NOT_ALLOWED, params={"reason": reason})
