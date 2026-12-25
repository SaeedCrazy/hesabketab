"""تسعیر ماندهٔ ارزی در پایان دوره (۰۳ §۵-۸؛ INV-LED-49 و 51).

ماندهٔ ارزی دست نمی‌خورد؛ فقط ماندهٔ آن به ارز پایه با نرخ روز پایان دوره برابر می‌شود و تفاوت، سود یا زیان تسعیر است. سند تسعیر
روز بعد برمی‌گردد، پس دورهٔ بعد باز از بهای ثبت‌شده شروع می‌شود و سود تحقق‌یافته دو بار حساب نمی‌شود.

قفل: پس از قفل تقویم شرکت، ردیف سال کامل قفل می‌شود. سندی که در راه است پیش از خواندن مانده‌ها می‌نشیند و سند بعدی پشت تسعیر می‌ماند؛
پس سنجش پایان تراکنش (`ledger.fx_revaluation_verify`) همیشه همان مانده‌هایی را می‌بیند که سند از رویشان ساخته شده است.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Final, Literal, NamedTuple
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.money import Amount, Rate
from hesabketab.ledger.api.access import audited, forbid_assistant_actor, refused, today
from hesabketab.ledger.api.closing_notices import ClosingNotices
from hesabketab.ledger.api.journal_access import may_post_soft_closed
from hesabketab.ledger.api.obstacles import LocalText
from hesabketab.ledger.api.posting import LedgerPostingService
from hesabketab.ledger.domain.posting import MAX_LINES, AccountRef, DimensionRef, PostingLine, PostingRequest
from hesabketab.ledger.api.rates import FxRateService
from hesabketab.ledger.domain.closing_texts import day_fa
from hesabketab.ledger.domain.fields import CatalogCode, Currency
from hesabketab.ledger.infra.calendar import CalendarRepository
from hesabketab.ledger.infra.closing import ClosingRepository, RevaluationNeed
from hesabketab.ledger.infra.company import CompanyLock, lock_company
from hesabketab.ledger.infra.fx_revaluation import FxRevaluationRepository
from hesabketab.ledger.infra.rates import RateRepository

__all__ = [
    "FxRevaluationService",
    "MissingRate",
    "RevaluationIn",
    "RevaluationLine",
    "RevaluationOut",
    "RevaluationRate",
]

OWN: Final = "ledger"
RUN_TYPE: Final = "ledger.fx_revaluation_run"
GAIN_KEY: Final = "ledger.fx.unrealized_gain"
LOSS_KEY: Final = "ledger.fx.unrealized_loss"
SHOWN_LINES: Final = 1_000
_DAY: Final = timedelta(days=1)
_ZERO: Final = Decimal(0)

Outcome = Literal["to_book", "booked", "unchanged", "nothing_to_book"]


class RevaluationIn(Dto):
    rate_type: CatalogCode | None = Field(
        default=None, description="Rate type to use; null means the default of the company, then of the business."
    )
    preview: StrictBool = Field(default=False, description="Only calculate; nothing is written.")


class RevaluationRate(Dto):
    currency: Currency
    rate: Rate
    rate_date: IsoDate = Field(description="The day of this rate; it can be a few days before the end of the period.")


class MissingRate(Dto):
    currency: Currency
    last_rate_date: IsoDate | None = Field(description="Null when no rate was ever recorded.")


class RevaluationDimension(Dto):
    type_code: str
    value_id: UUID
    code: str
    name: str


class RevaluationLine(Dto):
    account_id: UUID
    account_code: str
    account_name: str
    branch_id: UUID | None
    dimensions: list[RevaluationDimension]
    currency: Currency
    balance: Amount = Field(description="Balance in the foreign currency; debit positive.")
    balance_base: Amount = Field(description="Balance in the base currency before the revaluation.")
    rate: Rate
    target_base: Amount = Field(description="Balance in the base currency after the revaluation.")
    difference_base: Amount = Field(description="Positive: gain. Negative: loss.")


class RevaluationOut(Dto):
    period_id: UUID
    preview: StrictBool
    outcome: Outcome = Field(
        description="`to_book` only in a preview. `unchanged`: this period is already revalued at the same rates."
    )
    rate_type: str
    as_of: IsoDate
    reversal_date: IsoDate
    base_currency: Currency
    ready: StrictBool = Field(description="False while a rate is missing or older than the rate type allows.")
    missing_rates: list[MissingRate]
    rates: list[RevaluationRate]
    gain_base: Amount
    loss_base: Amount
    line_count: StrictInt
    lines: list[RevaluationLine] = Field(description=f"At most {SHOWN_LINES} lines; `line_count` counts them all.")
    run_id: UUID | None = None
    journal_id: UUID | None = None
    journal_reference: str | None = None
    reversal_journal_id: UUID | None = Field(
        default=None, description="Null until the first day of the next period, when it is reversed automatically."
    )
    replaced_run_id: UUID | None = Field(default=None, description="The earlier revaluation of this period, now void.")
    message: LocalText


class _Rates(NamedTuple):
    type_id: UUID
    type_code: str
    found: list[RevaluationRate]
    missing: list[MissingRate]


class _Undo(Exception):  # noqa: N818 - پیام داخلی است، نه خطا
    """پایان عمدی یک savepoint که فقط برای محاسبه بود؛ حاصل محاسبه همراهش است."""

    def __init__(self, out: RevaluationOut) -> None:
        self.out = out


class FxRevaluationService:
    def __init__(self) -> None:
        self._calendar = CalendarRepository()
        self._closing = ClosingRepository()
        self._rows = FxRevaluationRepository()
        self._rates = RateRepository()
        self._ledger = LedgerPostingService()
        self._notices = ClosingNotices()

    async def revalue(
        self, uow: UnitOfWork, company_id: UUID, period_id: UUID, *, rate_type: str | None, preview: bool
    ) -> RevaluationOut:
        """تسعیر یک دوره. اجرای دوباره با همان نرخ و همان مانده‌ها اثری ندارد؛ اگر چیزی عوض شده باشد، سند پیشین باطل می‌شود و
        سند تازه جای آن می‌نشیند، پس هیچ تفاوتی دو بار حساب نمی‌شود."""
        if preview:
            return await self._preview(uow, company_id, period_id, rate_type)
        forbid_assistant_actor(uow)
        await lock_company(uow, company_id, CompanyLock.CALENDAR)
        period = await self._period(uow, company_id, period_id)
        year = await self._closing.lock_year(uow, period["fiscal_year_id"])
        await self.reverse_due(uow, company_id, period["end_date"], raising=True)
        kind = await self._rate_type(uow, company_id, rate_type)
        needs, rates = await self._needs(uow, year, period, kind)
        if rates.missing:
            first = rates.missing[0]
            params = {"currency": first.currency, "last_rate_date": first.last_rate_date}
            raise ProblemError(ErrorCode.LEDGER_FX_RATE_MISSING, params=params)
        runs = await self._rows.active_runs(uow, company_id, period_id)
        if not needs and all(run["rate_type_id"] == rates.type_id for run in runs):
            # مانده‌ها همین حالا با نرخ روز می‌خواند: یا سند این دوره پیش‌تر خورده، یا چیزی برای تسعیر نیست
            outcome: Outcome = "unchanged" if runs else "nothing_to_book"
            return await self._out(uow, year, period, rates, needs, outcome, run=runs[0] if runs else None)
        replaced = await self._withdraw(uow, runs, period["end_date"])
        if replaced is not None:
            needs, rates = await self._needs(uow, year, period, kind)
        if not needs:
            return await self._out(uow, year, period, rates, needs, "nothing_to_book", replaced=replaced)
        run = await self._book(uow, period, rates, needs)
        return await self._out(uow, year, period, rates, needs, "booked", run=run, replaced=replaced)

    async def reverse_due(self, uow: UnitOfWork, company_id: UUID, last: date, *, raising: bool = False) -> int:
        """برگشت تسعیرهایی که روزشان تا `last` رسیده است؛ شمار برگشت‌خورده‌ها.

        هر برگشت جداست: دورهٔ بسته یا سالی که هنوز ساخته نشده فقط همان یکی را نگه می‌دارد و به مالکان خبر می‌دهد. با
        `raising` همان خطا به کاربری می‌رسد که دارد دورهٔ بعد را تسعیر می‌کند، چون بی این برگشت حسابش نادرست می‌شد.
        """
        await lock_company(uow, company_id, CompanyLock.CALENDAR)
        count = 0
        for run in await self._rows.due(uow, company_id, last):
            try:
                async with uow.savepoint():
                    await self._reverse(uow, run)
            except ProblemError as problem:
                if raising:
                    raise
                on = run["reversal_date"]
                await self._notices.reversal_failed(
                    uow, company_id=company_id, run_id=run["id"], on=on, problem=problem
                )
            else:
                count += 1
        return count

    async def reverse_all_due(self, uow: UnitOfWork) -> int:
        """کار روزانه: برگشت‌های رسیدهٔ همهٔ شرکت‌های کسب‌وکار."""
        now = today()
        return sum([await self.reverse_due(uow, company, now) for company in await self._rows.companies_due(uow, now)])

    # ------------------------------------------------------------ محاسبه

    async def _preview(
        self, uow: UnitOfWork, company_id: UUID, period_id: UUID, rate_type: str | None
    ) -> RevaluationOut:
        """همان عددهایی که ثبت می‌نشیند، بی نوشتن؛ نرخ‌های کم‌شده همه با هم گفته می‌شوند.

        اگر برگشت تسعیر دوره‌ای پیش‌تر هنوز ننشسته باشد، ثبت اول آن را می‌زند؛ پس پیش‌نمایش هم آن را می‌زند و پس می‌گیرد.
        """
        period = await self._period(uow, company_id, period_id)
        kind = await self._rate_type(uow, company_id, rate_type)
        if not await self._closing.due_reversals(uow, company_id, period["end_date"]):
            return await self._planned(uow, period, kind)
        try:
            async with uow.savepoint():
                await self.reverse_due(uow, company_id, period["end_date"], raising=True)
                raise _Undo(await self._planned(uow, period, kind))
        except _Undo as done:
            return done.out

    async def _planned(self, uow: UnitOfWork, period: RowMapping, kind: RowMapping) -> RevaluationOut:
        year = await self._calendar.year(uow, period["fiscal_year_id"])
        if year is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        runs = await self._rows.runs(uow, period["company_id"], period["id"])
        run = runs[0] if runs else None
        needs, rates = await self._needs(uow, year, period, kind)
        outcome: Outcome = "to_book" if needs else "nothing_to_book"
        if run is not None and not rates.missing:
            if not needs and run["rate_type_id"] == rates.type_id:
                outcome = "unchanged"
            else:  # سند پیشین باطل می‌شود، پس عددها بی آن سند حساب می‌شوند
                needs, rates = await self._needs(uow, year, period, kind, without=run["journal_id"])
                outcome = "to_book" if needs else "nothing_to_book"
        return await self._out(uow, year, period, rates, needs, outcome, run=run, preview=True)

    async def _period(self, uow: UnitOfWork, company_id: UUID, period_id: UUID) -> RowMapping:
        period = await self._calendar.period(uow, period_id)
        if period is None or period["company_id"] != company_id:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        if period["end_date"] > today():  # نرخ آن روز هنوز نیامده و سندهای دیگری هم در راه است
            params = {"end_date": period["end_date"]}
            raise ProblemError(ErrorCode.LEDGER_FX_PERIOD_NOT_ENDED, params=params)
        return period

    async def _rate_type(self, uow: UnitOfWork, company_id: UUID, code: str | None) -> RowMapping:
        kind = await FxRateService().type_for(uow, company_id, code)
        if kind is not None:
            return kind
        if code is not None:
            raise refused("/rate_type", ErrorCode.REFERENCE_NOT_FOUND)
        raise ProblemError(ErrorCode.LEDGER_FX_NO_RATE_TYPE)

    async def _needs(
        self,
        uow: UnitOfWork,
        year: RowMapping,
        period: RowMapping,
        kind: RowMapping,
        *,
        without: UUID | None = None,
    ) -> tuple[list[RevaluationNeed], _Rates]:
        company_id, as_of = period["company_id"], period["end_date"]
        currencies = await self._rows.currencies(uow, company_id, year["id"], as_of)
        points = await self._rates.latest_many(
            uow, [(kind["id"], currency) for currency in currencies], year["base_currency"], as_of
        )
        rates = _Rates(kind["id"], kind["code"], [], [])
        for currency in currencies:
            point = points.get((kind["id"], currency))
            if point is not None and point.is_fresh(as_of, kind["max_staleness_days"]):
                rates.found.append(RevaluationRate(currency=currency, rate=point.rate, rate_date=point.rate_date))
            else:
                last = None if point is None else point.rate_date
                rates.missing.append(MissingRate(currency=currency, last_rate_date=last))
        if rates.missing:
            return [], rates
        return await self._closing.revaluation_needs(uow, company_id, as_of, kind["id"], without=without), rates

    # ------------------------------------------------------------ ثبت

    async def _withdraw(self, uow: UnitOfWork, runs: Sequence[RowMapping], as_of: date) -> UUID | None:
        """اجرای پیشین همین دوره کنار می‌رود: اول برگشت آن باطل می‌شود، بعد خودش. هر دو در دفتر دیده می‌شوند."""
        for run in runs:
            reason = f"تسعیر دوبارهٔ دورهٔ منتهی به {day_fa(as_of)}"
            for journal_id in (run["reversal_journal_id"], run["journal_id"]):
                if journal_id is not None:
                    await self._ledger.void(uow, journal_id, reason=reason, caller_module=OWN)
            await self._rows.update(uow, run["id"], {"status": "voided"})
            audited(uow, f"{RUN_TYPE}.voided", run["id"], run["company_id"], as_of=as_of)
        return runs[-1]["id"] if runs else None

    async def _book(
        self, uow: UnitOfWork, period: RowMapping, rates: _Rates, needs: Sequence[RevaluationNeed]
    ) -> dict[str, UUID | None]:
        company_id, as_of = period["company_id"], period["end_date"]
        if len(needs) + 2 > MAX_LINES:
            raise ProblemError(ErrorCode.LEDGER_JOURNAL_TOO_MANY_LINES, params={"max": MAX_LINES})
        run_id = uuid7()
        request = PostingRequest(
            company_id=company_id,
            journal_date=as_of,
            journal_type="fx_revaluation",
            source_module=OWN,
            source_doc_type=RUN_TYPE,
            source_doc_id=run_id,
            description=f"تسعیر ماندهٔ ارزی تا {day_fa(as_of)}",
            lines=await self._lines(uow, needs, rates.type_code),
            soft_close_override=await may_post_soft_closed(uow, company_id),
        )
        posted = await self._ledger.post(uow, request)
        values = {
            "id": run_id,
            "company_id": company_id,
            "period_id": period["id"],
            "as_of_date": as_of,
            "rate_type_id": rates.type_id,
            "reversal_date": as_of + _DAY,
            "journal_id": posted.journal_id,
            "created_by": uow.ctx.principal.user_id,
        }
        await self._rows.insert(uow, values, {item.currency: item.rate for item in rates.found})
        gain, loss = _gain_and_loss(needs)
        audited(
            uow,
            f"{RUN_TYPE}.booked",
            run_id,
            company_id,
            as_of=as_of,
            rate_type=rates.type_code,
            rates={item.currency: item.rate for item in rates.found},
            gain_base=gain,
            loss_base=loss,
            journal_id=posted.journal_id,
        )
        run: dict[str, UUID | None] = {"id": run_id, "journal_id": posted.journal_id, "reversal_journal_id": None}
        if values["reversal_date"] > today():
            return run
        try:  # روز برگشت گذشته است؛ اگر آن دوره بسته باشد، کار روزانه دوباره امتحان می‌کند و چک‌لیست بستن آن را نشان می‌دهد
            async with uow.savepoint():
                run["reversal_journal_id"] = await self._reverse(uow, values)
        except ProblemError as problem:
            await self._notices.reversal_failed(
                uow, company_id=company_id, run_id=run_id, on=as_of + _DAY, problem=problem
            )
        return run

    async def _lines(
        self, uow: UnitOfWork, needs: Sequence[RevaluationNeed], rate_type: str
    ) -> tuple[PostingLine, ...]:
        """یک سطر تعدیل برای هر حساب، شعبه، تفصیلی و ارز؛ و جمع سود و جمع زیان جدا، تا هیچ‌کدام دیگری را پنهان نکند."""
        dims = await self._rows.dimensions(uow, {value for need in needs for value in need.dims if value is not None})
        lines = [
            PostingLine(
                account=AccountRef(account_id=need.account_id),
                side="debit" if need.delta_base > 0 else "credit",
                amount=_ZERO,
                currency=need.currency,
                rate_type=rate_type,
                amount_base=abs(need.delta_base),
                line_kind="base_adjustment",
                branch_id=need.branch_id,
                dimensions=tuple(
                    DimensionRef(type_code=dims[value]["type_code"], value_id=value)
                    for value in need.dims
                    if value is not None
                ),
            )
            for need in needs
        ]
        gain, loss = _gain_and_loss(needs)
        results: tuple[tuple[str, Literal["debit", "credit"], Decimal], ...] = (
            (GAIN_KEY, "credit", gain),
            (LOSS_KEY, "debit", loss),
        )
        for key, side, amount in results:
            if amount:
                account = AccountRef(posting_key=key)
                lines.append(PostingLine(account=account, side=side, amount=amount))
        return tuple(lines)

    async def _reverse(self, uow: UnitOfWork, run: Mapping[str, object] | RowMapping) -> UUID:
        journal_id, on = run["journal_id"], run["reversal_date"]
        if not isinstance(journal_id, UUID) or not isinstance(on, date):
            raise RuntimeError("a revaluation run has a journal and a reversal date")
        company_id = UUID(str(run["company_id"]))
        done = await self._ledger.reverse(
            uow,
            journal_id,
            on=on,
            caller_module=OWN,
            description=f"برگشت تسعیر تا {day_fa(on - _DAY)}",
            soft_close_override=uow.ctx.principal.kind == "system" or await may_post_soft_closed(uow, company_id),
        )
        run_id = UUID(str(run["id"]))
        await self._rows.update(uow, run_id, {"reversal_journal_id": done.journal_id})
        audited(uow, f"{RUN_TYPE}.reversed", run_id, company_id, date=on, journal_id=done.journal_id)
        return done.journal_id

    # ------------------------------------------------------------ پاسخ

    async def _out(
        self,
        uow: UnitOfWork,
        year: RowMapping,
        period: RowMapping,
        rates: _Rates,
        needs: Sequence[RevaluationNeed],
        outcome: Outcome,
        *,
        run: Mapping[str, UUID | None] | RowMapping | None = None,
        replaced: UUID | None = None,
        preview: bool = False,
    ) -> RevaluationOut:
        shown = needs[:SHOWN_LINES]
        accounts = await self._rows.accounts(uow, {need.account_id for need in shown})
        dims = await self._rows.dimensions(uow, {value for need in shown for value in need.dims if value is not None})
        gain, loss = _gain_and_loss(needs)
        journal_id = None if run is None else run["journal_id"]
        reference = None if journal_id is None else await self._rows.reference_of(uow, journal_id)
        return RevaluationOut(
            period_id=period["id"],
            preview=preview,
            outcome=outcome,
            rate_type=rates.type_code,
            as_of=period["end_date"],
            reversal_date=period["end_date"] + _DAY,
            base_currency=year["base_currency"],
            ready=not rates.missing,
            missing_rates=rates.missing,
            rates=rates.found,
            gain_base=gain,
            loss_base=loss,
            line_count=len(needs),
            lines=[
                RevaluationLine(
                    account_id=need.account_id,
                    account_code=accounts[need.account_id]["code"],
                    account_name=accounts[need.account_id]["name"],
                    branch_id=need.branch_id,
                    dimensions=[
                        RevaluationDimension(
                            type_code=dims[value]["type_code"],
                            value_id=value,
                            code=dims[value]["code"],
                            name=dims[value]["name"],
                        )
                        for value in need.dims
                        if value is not None
                    ],
                    currency=need.currency,
                    balance=need.balance_txn,
                    balance_base=need.balance_base,
                    rate=need.rate,
                    target_base=need.target_base,
                    difference_base=need.delta_base,
                )
                for need in shown
            ],
            run_id=None if run is None else run["id"],
            journal_id=journal_id,
            journal_reference=reference,
            reversal_journal_id=None if run is None else run["reversal_journal_id"],
            replaced_run_id=replaced,
            message=_message(outcome, period["end_date"], rates, reversed_=_is_reversed(run)),
        )


def _is_reversed(run: Mapping[str, UUID | None] | RowMapping | None) -> bool:
    return run is not None and run["reversal_journal_id"] is not None


def _gain_and_loss(needs: Sequence[RevaluationNeed]) -> tuple[Decimal, Decimal]:
    gain = sum((need.delta_base for need in needs if need.delta_base > 0), _ZERO)
    loss = -sum((need.delta_base for need in needs if need.delta_base < 0), _ZERO)
    return gain, loss


def _message(outcome: Outcome, as_of: date, rates: _Rates, *, reversed_: bool) -> LocalText:
    day, following = day_fa(as_of), as_of + _DAY
    if rates.missing:
        return LocalText(
            fa=f"نرخ بعضی ارزها در {day} نیست یا کهنه است. اول نرخ آن‌ها را وارد کنید.",
            en=f"Some currencies have no fresh rate on {as_of}. Enter their rates first.",
        )
    if outcome == "unchanged":
        return LocalText(
            fa=f"تسعیر تا {day} پیش‌تر ثبت شده و مانده‌ها با نرخ روز می‌خواند. سند تازه‌ای لازم نیست.",
            en=f"The revaluation of {as_of} is already booked and the balances match the rates. Nothing changed.",
        )
    if outcome == "nothing_to_book":
        return LocalText(
            fa=f"ماندهٔ ارزی‌ای که با نرخ {day} نخواند نیست. سندی لازم نیست.",
            en=f"No foreign balance differs from the rates of {as_of}. No voucher is needed.",
        )
    if outcome == "to_book":
        return LocalText(
            fa=f"این سند با تاریخ {day} ثبت می‌شود و در {day_fa(following)} خودکار برمی‌گردد.",
            en=f"The voucher will be dated {as_of} and reversed automatically on {following}.",
        )
    if reversed_:
        return LocalText(
            fa=f"تسعیر تا {day} ثبت شد و سند برگشت آن هم در {day_fa(following)} نشست.",
            en=f"The revaluation of {as_of} is booked, and so is its reversal on {following}.",
        )
    return LocalText(
        fa=f"تسعیر تا {day} ثبت شد. برگشت آن در {day_fa(following)} خودکار انجام می‌شود.",
        en=f"The revaluation of {as_of} is booked. It is reversed automatically on {following}.",
    )
