"""بستن، بازگشایی و قفل سال مالی (۰۳ §۵-۷؛ D-L11؛ INV-LED-20، 28، 29، 31 و 49).

بستن سال یک تراکنش است: یا هر چهار سند پایان سال و افتتاحیهٔ سال بعد هست یا هیچ‌کدام. سطرها را پایگاه داده از خود دفتر می‌سازد
(`ledger.year_end_lines`)، پس سال صدهزار حسابی هم به حافظهٔ برنامه نمی‌آید.

بستن سال برگشت دارد، تا وقتی روز آخر سال یا افتتاحیهٔ سال بعد قطعی نشده باشد. بازگشایی همان سندها را باطل می‌کند و نگه می‌دارد؛
بستن دوباره، سندهای تازه با شماره‌های بعدی می‌زند.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Final, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.contracts.events.ledger import FiscalYearClosed, FiscalYearLocked, FiscalYearReopened
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.money import Rate, SignedAmount
from hesabketab.ledger.api.access import audited, forbid_assistant_actor
from hesabketab.ledger.api.calendar import FiscalCalendarService
from hesabketab.ledger.api.finalization import FinalizationService
from hesabketab.ledger.api.journal_access import Problems
from hesabketab.ledger.api.obstacles import ClosingObstacle, LocalText, refuse
from hesabketab.ledger.api.posting import LedgerPostingService
from hesabketab.ledger.api.posting_lines import LineResolver, VoucherContext
from hesabketab.ledger.api.year_checklist import RETAINED_KEY, ROUNDING_KEY, SUMMARY_KEY, ClosePlan, YearChecklist
from hesabketab.ledger.domain.closing_texts import fiscal_year_link
from hesabketab.ledger.domain.fields import Reason
from hesabketab.ledger.domain.posting import AccountRef, PostingLine
from hesabketab.ledger.domain.words import reason_text
from hesabketab.ledger.infra.calendar import CalendarRepository
from hesabketab.ledger.infra.closing import ClosingRepository, YearEndTotals
from hesabketab.ledger.infra.company import CompanyLock, lock_company, minor_unit_of
from hesabketab.ledger.infra.posting import PostingRepository
from hesabketab.ledger.infra.tables_posting import DIMS

__all__ = [
    "CLOSE_STEPS",
    "REOPEN_STEPS",
    "CloseChecklistOut",
    "NextYearOut",
    "YearCloseRunOut",
    "YearEndOrder",
    "YearEndService",
    "YearLockIn",
    "YearReopenIn",
    "YearResult",
]

OWN: Final = "ledger"
RUN_TYPE: Final = "ledger.year_close_run"
YEAR_TYPE: Final = "ledger.fiscal_year"
CLOSE_STEPS: Final = 6  # چک‌لیست، سه سند بستن، افتتاحیه، سنجش پایانی
REOPEN_STEPS: Final = 5  # چهار ابطال، و باز شدن سال
_ZERO: Final = Decimal(0)
_ONE: Final = Decimal(1)
_SHOWN_RUNS: Final = 20

Progress = Callable[[int], Awaitable[None]]
YearResult = Literal["profit", "loss", "zero"]


class YearReopenIn(Dto):
    reason: Reason


class YearLockIn(Dto):
    reason: Reason


class YearCloseRunOut(Dto):
    """One close of the year. A reverted run keeps its vouchers, now void."""

    id: UUID
    status: Literal["running", "completed", "reverted", "failed"]
    conversion_factor: Rate = Field(description="1, unless the next year uses the new currency.")
    result: YearResult | None
    net_result_base: SignedAmount | None = Field(description="Profit of the year; negative for a loss.")
    pl_closing_journal_id: UUID | None
    re_transfer_journal_id: UUID | None = Field(description="Null when the result was zero.")
    balance_closing_journal_id: UUID | None
    opening_journal_id: UUID | None = Field(description="The opening voucher of the next year.")
    started_by: UUID | None
    started_at: AwareDatetime
    completed_at: AwareDatetime | None
    reverted_at: AwareDatetime | None

    @classmethod
    def from_row(cls, row: RowMapping) -> Self:
        names = [name for name in cls.model_fields if name != "result"]
        net = row["net_result_base"]
        return cls(**{name: row[name] for name in names}, result=None if net is None else _result(net))


class NextYearOut(Dto):
    id: UUID | None = Field(description="Null when closing will create the year.")
    code: str
    start_date: IsoDate
    end_date: IsoDate
    base_currency: str


class CloseChecklistOut(Dto):
    fiscal_year_id: UUID
    status: Literal["open", "closing", "closed", "locked"]
    can_close: StrictBool
    can_reopen: StrictBool
    can_lock: StrictBool
    obstacles: list[ClosingObstacle] = Field(description="What stands in the way of the close; empty once closed.")
    result: YearResult
    net_result_base: SignedAmount = Field(description="Profit of the year so far; negative for a loss.")
    base_currency: str
    next_year: NextYearOut
    conversion_factor: Rate
    runs: list[YearCloseRunOut] = Field(description=f"The latest {_SHOWN_RUNS} closes, newest first.")
    message: LocalText


@dataclass(frozen=True, slots=True)
class YearEndOrder:
    """کار پس‌زمینه‌ای که بستن را اجرا می‌کند، و کسی که خواسته است؛ کار پس‌زمینه خودش کاربر ندارد."""

    job_id: UUID
    requested_by: UUID | None


async def _silent(_done: int) -> None:
    return None


class YearEndService:
    def __init__(self) -> None:
        self._calendar = CalendarRepository()
        self._years = FiscalCalendarService()
        self._rows = ClosingRepository()
        self._checklist = YearChecklist()
        self._posting = PostingRepository()
        self._ledger = LedgerPostingService()
        self._finalization = FinalizationService()

    # ------------------------------------------------------------ خواندن

    async def checklist(self, uow: UnitOfWork, fiscal_year_id: UUID) -> CloseChecklistOut:
        year = await self._year(uow, fiscal_year_id)
        plan = await self._checklist.plan(uow, year)
        runs = await self._rows.runs(uow, fiscal_year_id)
        is_open = year["status"] == "open"
        reopening = None if year["status"] != "closed" else self._reopen_refusal(year, plan.following)
        done = next((run["net_result_base"] for run in runs if run["status"] == "completed"), None)
        net = plan.result if done is None else done
        following = plan.following
        return CloseChecklistOut(
            fiscal_year_id=fiscal_year_id,
            status=year["status"],
            can_close=is_open and plan.ready,
            can_reopen=year["status"] == "closed" and reopening is None,
            can_lock=year["status"] == "closed",
            obstacles=list(plan.obstacles) if is_open else [],
            result=_result(net),
            net_result_base=net,
            base_currency=year["base_currency"],
            next_year=NextYearOut(
                id=None if following is None else following["id"],
                code=plan.following_code,
                start_date=plan.following_start,
                end_date=plan.following_end,
                base_currency=plan.following_currency,
            ),
            conversion_factor=plan.factor,
            runs=[YearCloseRunOut.from_row(run) for run in runs[:_SHOWN_RUNS]],
            message=_checklist_message(year["status"], plan, reopening),
        )

    async def run(self, uow: UnitOfWork, run_id: UUID) -> YearCloseRunOut:
        row = await self._rows.run(uow, run_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return YearCloseRunOut.from_row(row)

    async def check_close(self, uow: UnitOfWork, fiscal_year_id: UUID) -> None:
        """همان سنجش بستن، پیش از فرستادن کار به صف؛ کاربر موانع را همان لحظه می‌بیند."""
        forbid_assistant_actor(uow)
        year = await self._year(uow, fiscal_year_id)
        self._must_be(year, "open")
        plan = await self._checklist.plan(uow, year)
        if not plan.ready:
            raise refuse(ErrorCode.LEDGER_YEAR_CLOSE_BLOCKED, plan.obstacles)

    async def check_reopen(self, uow: UnitOfWork, fiscal_year_id: UUID) -> UUID:
        """شناسهٔ اجرای بستنی که برمی‌گردد."""
        forbid_assistant_actor(uow)
        year = await self._year(uow, fiscal_year_id)
        self._must_be(year, "closed")
        refusal = self._reopen_refusal(year, await self._rows.next_year(uow, fiscal_year_id))
        if refusal is not None:
            raise _not_allowed(refusal)
        run = await self._completed(uow, fiscal_year_id)
        run_id: UUID = run["id"]
        return run_id

    # ------------------------------------------------------------ بستن

    async def close(
        self,
        uow: UnitOfWork,
        fiscal_year_id: UUID,
        *,
        order: YearEndOrder | None = None,
        progress: Progress = _silent,
    ) -> UUID:
        """همهٔ سندهای پایان سال در همین تراکنش. تکرار همان کار پس‌زمینه پس از قطع ناگهانی، اجرای بار اول را برمی‌گرداند."""
        forbid_assistant_actor(uow)
        year = await self._year(uow, fiscal_year_id)
        await lock_company(uow, year["company_id"], CompanyLock.CALENDAR)
        done = await self._done_by(uow, fiscal_year_id, order)
        if done is not None:
            return done
        year = await self._rows.lock_year(uow, fiscal_year_id)
        self._must_be(year, "open")
        plan = await self._checklist.plan(uow, year)
        if not plan.ready:
            raise refuse(ErrorCode.LEDGER_YEAR_CLOSE_BLOCKED, plan.obstacles)
        following = await self._following(uow, plan)
        requested_by = order.requested_by if order is not None else uow.ctx.principal.user_id
        await self._calendar.set_year(uow, fiscal_year_id, {"status": "closing"})
        run_id = uuid7()
        run = {
            "id": run_id,
            "company_id": year["company_id"],
            "fiscal_year_id": fiscal_year_id,
            "next_fiscal_year_id": following["id"],
            "conversion_factor": plan.factor,
            "started_by": requested_by,
            "summary": {} if order is None else {"job_id": str(order.job_id)},
        }
        await self._rows.insert_run(uow, run)
        await progress(1)
        books = _Books(run_id, year, following, plan, requested_by)
        net = await self._vouchers(uow, books, progress)
        await self._calendar.set_year(uow, following["id"], {"opening_state": "posted"})
        problems = await self._rows.year_problems(uow, fiscal_year_id)
        if problems:  # سندها از خود دفتر ساخته شده‌اند، پس این خطای برنامه است، نه دادهٔ کاربر؛ هیچ چیزی ثبت نمی‌شود
            raise RuntimeError(f"year close left {len(problems)} differences, first: {problems[0].problem}")
        await self._calendar.set_year(uow, fiscal_year_id, {"status": "closed"})
        await self._rows.update_run(uow, run_id, {"status": "completed", "net_result_base": net})
        event = FiscalYearClosed(fiscal_year_id=fiscal_year_id, run_id=run_id, net_result_base=format(net, "f"))
        self._record(
            uow, event, year, "closed", ("open", "closed"),
            run_id=run_id, net_result_base=net, next_fiscal_year_id=following["id"],
            conversion_factor=plan.factor, requested_by=requested_by,
        )  # fmt: skip
        await progress(CLOSE_STEPS)
        return run_id

    async def _following(self, uow: UnitOfWork, plan: ClosePlan) -> RowMapping:
        """سال بعد، ساخته‌شده و قفل. قفلش پیش از هر شمارهٔ عطف گرفته می‌شود: کسی که در سال بعد ثبت می‌کند اول سال و بعد
        شماره را می‌گیرد، و ترتیب برعکس با او بن‌بست می‌ساخت."""
        if plan.following is not None:
            return await self._rows.lock_year(uow, plan.following["id"])
        created = await self._years.create_year(
            uow,
            plan.year["company_id"],
            code=plan.following_code,
            start=plan.following_start,
            end=plan.following_end,
            scheme="jalali_month",
        )
        return await self._rows.lock_year(uow, created)

    async def _vouchers(self, uow: UnitOfWork, books: _Books, progress: Progress) -> Decimal:
        """چهار سند به ترتیب؛ سود سال (منفی یعنی زیان). سندی که سطری ندارد زده نمی‌شود و شماره هم نمی‌گیرد."""
        summary = await self._counter(uow, books, SUMMARY_KEY)
        closing_pl = await self._voucher(uow, books, "closing_pl", summary)
        net = _ZERO if closing_pl is None else -closing_pl.counter_base
        await progress(2)
        if net:  # سود صفر چیزی برای انتقال به سود انباشته ندارد
            await self._voucher(uow, books, "closing_re", await self._counter(uow, books, RETAINED_KEY))
        await progress(3)
        if await self._voucher(uow, books, "closing_balance", {}) is None:
            # همهٔ حساب‌ها دقیقاً صفر شد: افتتاحیه‌ای نمی‌ماند که سال بعد با آن شروع شود
            link = fiscal_year_link(books.year["id"])
            found = ClosingObstacle.own("no_activity", ref=books.year["name"], link=link)
            raise refuse(ErrorCode.LEDGER_YEAR_CLOSE_BLOCKED, [found])
        await progress(4)
        rounding = {} if books.plan.factor == _ONE else await self._counter(uow, books, ROUNDING_KEY, opening=True)
        await self._voucher(uow, books, "opening", rounding)
        await progress(5)
        return net

    async def _counter(self, uow: UnitOfWork, books: _Books, key: str, *, opening: bool = False) -> dict[str, Any]:
        """حساب طرف مقابل از نگاشت؛ مبلغش را پایگاه داده حساب می‌کند."""
        year = books.following if opening else books.year
        minor_unit = await minor_unit_of(uow, year["base_currency"])
        if minor_unit is None:
            raise ProblemError(ErrorCode.LEDGER_FX_NO_RATE_TYPE)
        problems = Problems()
        context = VoucherContext(
            company_id=year["company_id"],
            on=year["start_date"] if opening else year["end_date"],
            kind=await self._posting.journal_type(uow, "opening" if opening else "closing_pl"),
            source_module=OWN,
            base_currency=year["base_currency"],
            minor_unit=minor_unit,
            rounding_mode="half_up",
            default_rate_type_id=None,
            branch_id=None,
            attributes={},
            dry_run=False,
        )
        line = PostingLine(account=AccountRef(posting_key=key), side="credit", amount=_ONE)
        found = await LineResolver(uow, context, problems).resolve([line])
        problems.raise_if_any()
        counter = found[0]
        return {
            "account_id": counter.account_id,
            "branch_id": counter.branch_id,
            **dict(zip(DIMS, counter.dims, strict=True)),
            "posting_key": key,
            "posting_rule_id": counter.posting_rule_id,
        }

    async def _voucher(
        self, uow: UnitOfWork, books: _Books, step: str, counter: Mapping[str, Any]
    ) -> YearEndTotals | None:
        """یک سند پایان سال با همان نوع، شماره، رویداد و ممیزی هر سند دیگر؛ None یعنی سطری نداشت."""
        rates = books.plan.rate_type_id
        total = await self._rows.year_end_totals(uow, books.run_id, step, rates, counter)
        if not total.line_count:
            return None
        opening = step == "opening"
        year = books.following if opening else books.year
        day = year["start_date"] if opening else year["end_date"]
        found = await self._posting.day(uow, year["company_id"], day, lock=True)
        if found is None:
            raise RuntimeError("a fiscal year covers its own first and last day")
        kind = await self._posting.journal_type(uow, step)
        journal_id = uuid7()
        header = {
            "tenant_id": uow.tenant_id,
            "id": journal_id,
            "company_id": year["company_id"],
            "fiscal_year_id": year["id"],
            "period_id": found.period_id,
            "branch_id": None,
            "journal_date": day,
            "journal_type": step,
            "entry_class": kind["entry_class"],
            "class_rank": kind["class_rank"],
            "status": "temporary",
            "description": _description(step, books),
            "source_module": OWN,
            "source_doc_type": RUN_TYPE,
            "source_doc_id": books.run_id,
            "source_doc_no": None,
            "source_event": step,
            "base_currency": year["base_currency"],
            "line_count": total.line_count,
            "total_debit_base": total.total_debit_base,
            "total_credit_base": total.total_credit_base,
            "memo_debit_base": total.memo_debit_base,
            "memo_credit_base": total.memo_credit_base,
            "input_amount_unit": None,
            "soft_close_override": False,
            "adjusts_journal_id": None,
            "recurring_journal_id": None,
            "approval_request_id": None,
            "legacy_ref": None,
            "legacy_permanent_no": None,
            "posted_by": books.requested_by,
        }
        await self._ledger.record(uow, header, self._rows.year_end_write(header, books.run_id, rates, counter))
        await self._rows.update_run(uow, books.run_id, {_RUN_COLUMNS[step]: journal_id})
        return total

    # ------------------------------------------------------------ بازگشایی

    async def reopen(
        self,
        uow: UnitOfWork,
        fiscal_year_id: UUID,
        reason: str,
        *,
        run_id: UUID | None = None,
        requested_by: UUID | None = None,
        progress: Progress = _silent,
    ) -> UUID:
        """برگشت بستن سال، برای اصلاح. سندهای پایان سال باطل می‌شوند و می‌مانند؛ دوره‌ها بسته می‌مانند و هر کدام جدا باز می‌شود.

        `run_id` اجرایی است که کاربر دیده است: اگر همان پیش‌تر برگشته باشد، تکرار کار اثری ندارد.
        """
        forbid_assistant_actor(uow)
        why = reason_or_error(reason)
        year = await self._year(uow, fiscal_year_id)
        await lock_company(uow, year["company_id"], CompanyLock.CALENDAR)
        if run_id is not None:
            asked = await self._rows.run(uow, run_id)
            if asked is not None and asked["status"] == "reverted":
                return run_id
        year = await self._rows.lock_year(uow, fiscal_year_id)
        self._must_be(year, "closed")
        run = await self._completed(uow, fiscal_year_id)
        following = await self._rows.lock_year(uow, run["next_fiscal_year_id"])
        refusal = self._reopen_refusal(year, following)
        if refusal is not None:
            raise _not_allowed(refusal)
        await self._calendar.set_year(uow, fiscal_year_id, {"status": "closing"})
        for done, name in enumerate(reversed(_RUN_COLUMNS.values()), start=1):  # از آخر به اول
            if run[name] is not None:
                await self._ledger.void(uow, run[name], reason=why, caller_module=OWN)
            await progress(done)
        await self._calendar.set_year(uow, following["id"], {"opening_state": "pending"})
        await self._calendar.set_year(uow, fiscal_year_id, {"status": "open"})
        await self._rows.update_run(uow, run["id"], {"status": "reverted"})
        net = run["net_result_base"]
        event = FiscalYearReopened(fiscal_year_id=fiscal_year_id, run_id=run["id"], net_result_base=_plain(net))
        by = requested_by or uow.ctx.principal.user_id
        self._record(
            uow, event, year, "reopened", ("closed", "open"), reason=why, run_id=run["id"], requested_by=by,
        )  # fmt: skip
        await progress(REOPEN_STEPS)
        done_id: UUID = run["id"]
        return done_id

    # ------------------------------------------------------------ قفل

    async def lock(self, uow: UnitOfWork, fiscal_year_id: UUID, reason: str) -> None:
        """پایان کار سال: همهٔ سندها قطعی، همهٔ دوره‌ها قفل و سال قفل. برگشت ندارد؛ اصلاح بعدی سند تعدیلات سنواتی در سال جاری است."""
        forbid_assistant_actor(uow)
        why = reason_or_error(reason)
        year = await self._year(uow, fiscal_year_id)
        await lock_company(uow, year["company_id"], CompanyLock.CALENDAR)
        year = await self._rows.lock_year(uow, fiscal_year_id)
        self._must_be(year, "closed")
        run = await self._completed(uow, fiscal_year_id)
        final = await self._finalization.finalize_through(uow, fiscal_year_id, year["end_date"])
        for period in await self._calendar.periods(uow, [fiscal_year_id]):
            if period["status"] != "locked":
                await self._years.set_period_status(uow, period["id"], "locked", reason=why)
        await self._calendar.set_year(uow, fiscal_year_id, {"status": "locked"})
        net = run["net_result_base"]
        event = FiscalYearLocked(fiscal_year_id=fiscal_year_id, run_id=run["id"], net_result_base=_plain(net))
        self._record(
            uow, event, year, "locked", ("closed", "locked"),
            reason=why, run_id=run["id"], vouchers=final.vouchers, to_permanent_no=final.to_permanent_no,
        )  # fmt: skip

    # ------------------------------------------------------------ درون سرویس

    async def _year(self, uow: UnitOfWork, fiscal_year_id: UUID) -> RowMapping:
        row = await self._calendar.year(uow, fiscal_year_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    async def _completed(self, uow: UnitOfWork, fiscal_year_id: UUID) -> RowMapping:
        for run in await self._rows.runs(uow, fiscal_year_id):
            if run["status"] == "completed":
                return run
        raise RuntimeError("a closed year has a completed close run")

    async def _done_by(self, uow: UnitOfWork, fiscal_year_id: UUID, order: YearEndOrder | None) -> UUID | None:
        if order is None:
            return None
        for run in await self._rows.runs(uow, fiscal_year_id):
            if run["summary"].get("job_id") == str(order.job_id) and run["status"] == "completed":
                run_id: UUID = run["id"]
                return run_id
        return None

    @staticmethod
    def _must_be(year: RowMapping, status: str) -> None:
        if year["status"] != status:
            raise _not_allowed(f"year_is_{year['status']}")

    @staticmethod
    def _reopen_refusal(year: RowMapping, following: RowMapping | None) -> str | None:
        """دلیلی که بازگشایی سال بسته را ناممکن کرده است."""
        if year["finalized_through"] is not None and year["finalized_through"] >= year["end_date"]:
            return "finalized"
        if following is None:
            return None
        if following["finalized_through"] is not None:
            return "next_year_finalized"
        return None if following["status"] == "open" else "next_year_closed"

    @staticmethod
    def _record(
        uow: UnitOfWork,
        event: FiscalYearClosed | FiscalYearReopened | FiscalYearLocked,
        year: RowMapping,
        action: str,
        change: tuple[str, str],
        *,
        reason: str | None = None,
        **details: Any,
    ) -> None:
        uow.record_event(event, aggregate_type=YEAR_TYPE, aggregate_id=year["id"], company_id=year["company_id"])
        audited(
            uow,
            f"{YEAR_TYPE}.{action}",
            year["id"],
            year["company_id"],
            changes={"status": change},
            reason=reason,
            **details,
        )


@dataclass(frozen=True, slots=True)
class _Books:
    run_id: UUID
    year: RowMapping
    following: RowMapping
    plan: ClosePlan
    requested_by: UUID | None


_RUN_COLUMNS: Final[Mapping[str, str]] = {
    "closing_pl": "pl_closing_journal_id",
    "closing_re": "re_transfer_journal_id",
    "closing_balance": "balance_closing_journal_id",
    "opening": "opening_journal_id",
}


def reason_or_error(reason: str) -> str:
    try:
        return reason_text(reason)
    except ValueError:
        raise ProblemError(ErrorCode.LEDGER_REQUEST_REASON_REQUIRED) from None


def _not_allowed(reason: str) -> ProblemError:
    return ProblemError(ErrorCode.LEDGER_FISCAL_YEAR_TRANSITION_NOT_ALLOWED, params={"reason": reason})


def _plain(net: Decimal | None) -> str | None:
    return None if net is None else format(net, "f")


def _result(net: Decimal) -> YearResult:
    if not net:
        return "zero"
    return "profit" if net > 0 else "loss"


def _description(step: str, books: _Books) -> str:
    name, following = books.year["name"], books.following["name"]
    return {
        "closing_pl": f"بستن حساب‌های درآمد و هزینه، {name}",
        "closing_re": f"انتقال نتیجهٔ {name} به سود و زیان انباشته",
        "closing_balance": f"سند اختتامیه، {name}",
        "opening": f"سند افتتاحیه، {following}",
    }[step]


_REFUSALS: Final[Mapping[str, LocalText]] = {
    "finalized": LocalText(
        fa="سال بسته است و روز آخرش قطعی شده، پس دیگر باز نمی‌شود.",
        en="The year is closed and its last day is final, so it cannot be reopened.",
    ),
    "next_year_finalized": LocalText(
        fa="سال بسته است. سال بعد سند قطعی دارد، پس این سال دیگر باز نمی‌شود.",
        en="The year is closed. The next year has final vouchers, so this year cannot be reopened.",
    ),
    "next_year_closed": LocalText(
        fa="سال بسته است. برای باز کردن آن، اول سال بعد را باز کنید.",
        en="The year is closed. To reopen it, reopen the next year first.",
    ),
}


def _checklist_message(status: str, plan: ClosePlan, reopening: str | None) -> LocalText:
    if status == "locked":
        return LocalText(
            fa="سال قفل است. اصلاح آن با سند تعدیلات سنواتی در سال جاری انجام می‌شود.",
            en="The year is locked. Correct it with a prior-period adjustment in the current year.",
        )
    if status == "closed":
        return _REFUSALS.get(reopening or "") or LocalText(
            fa="سال بسته است. تا وقتی قطعی نشده، می‌شود آن را باز و دوباره بست.",
            en="The year is closed. Until it is final you can reopen it and close it again.",
        )
    if not plan.ready:
        return LocalText(
            fa="چند کار مانده است. پس از تمام شدن آن‌ها سال بسته می‌شود.",
            en="Some work is left. The year can be closed after it is done.",
        )
    return LocalText(
        fa="سال آمادهٔ بستن است: حساب‌های درآمد و هزینه بسته می‌شوند، نتیجه به سود و زیان انباشته می‌رود و مانده‌ها "
        "افتتاحیهٔ سال بعد می‌شوند.",
        en="The year is ready: income and expense accounts are closed, the result goes to retained earnings and the "
        "balances open the next year.",
    )
