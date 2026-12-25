"""قطعی‌کردن دفتر (۰۳ §۵-۶؛ INV-LED-21 تا 23).

قطعی‌کردن برگشت ندارد: سندهای موقت تا آن روز شمارهٔ دائم بی‌فاصله می‌گیرند، در زنجیرهٔ درهم می‌نشینند و دیگر نه باطل می‌شوند و نه
سندی پیش از آن روز ثبت می‌شود. پس درخواست با `preview` اول می‌گوید چه چیزی ثابت می‌شود و چه مانعی هست. ترتیب شماره‌ها، درهم و
همهٔ سدها در پایگاه داده است (`ledger.finalize_through`)؛ این‌جا فقط موانع خوانا و تکه‌کردن کار بلند است.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from typing import Final
from uuid import UUID

from pydantic import Field, StrictBool, StrictInt
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.contracts.events.ledger import FiscalYearFinalized
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.installed import installed_modules
from hesabketab.ledger.api.access import audited, forbid_assistant_actor, refused, today
from hesabketab.ledger.api.calendar import CloseBlocker, period_close_hook
from hesabketab.ledger.api.obstacles import ClosingObstacle, LocalText, refuse, stopping
from hesabketab.ledger.domain.closing_texts import (
    count_fa,
    day_fa,
    fiscal_year_link,
    fx_link,
    journal_link,
    journals_link,
    opening_link,
    recurring_link,
)
from hesabketab.ledger.domain.fields import Reason
from hesabketab.ledger.infra.calendar import CalendarRepository
from hesabketab.ledger.infra.closing import ClosingRepository, Found
from hesabketab.ledger.infra.company import CompanyLock, config_of, lock_company

__all__ = ["FinalizationService", "FinalizeIn", "FinalizeResult"]

OWN: Final = "ledger"
OPENING_KEY: Final = "ledger.opening_balance_clearing"
# یک دستور پایگاه داده پانزده ثانیه وقت دارد و هزار سند کم‌تر از سه‌دهم ثانیه می‌برد (ADR 0021)
CHUNK: Final = 10_000
MAX_VOUCHERS: Final = 50_000
_DAY: Final = timedelta(days=1)


class FinalizeIn(Dto):
    through: IsoDate = Field(description="Every temporary voucher up to and including this day becomes permanent.")
    preview: StrictBool = Field(default=False, description="Only show what would happen and what stands in the way.")
    override_blockers: StrictBool = Field(
        default=False, description="Go on although some obstacles with `can_override` remain. Needs a reason."
    )
    reason: Reason | None = None


class FinalizeResult(Dto):
    """What a finalization fixed, or in a preview what it would fix. A finalization cannot be undone."""

    fiscal_year_id: UUID
    through: IsoDate = Field(description="The last finalized day after this request.")
    previous_through: IsoDate | None
    preview: StrictBool
    vouchers: StrictInt = Field(description="Vouchers that became permanent; zero when nothing was left.")
    from_permanent_no: StrictInt | None
    to_permanent_no: StrictInt | None
    chain_head: str | None = Field(description="Hash of the last permanent voucher (hex). Null in a preview.")
    ready: StrictBool = Field(description="False when an obstacle that cannot be overridden remains.")
    obstacles: list[ClosingObstacle]
    message: LocalText = Field(description="One plain sentence to show before and after the action.")


class LedgerPeriodClose:
    """سهم خود دفتر کل در `period_close_hook`: پیش‌نویس، سند منتظر تأیید، سند تکرارشونده و برگشت تسعیر مانده در دوره."""

    module = OWN

    def __init__(self) -> None:
        self._rows = ClosingRepository()

    async def blockers(
        self, uow: UnitOfWork, company_id: UUID, period_from: date, period_to: date
    ) -> list[CloseBlocker]:
        year = await CalendarRepository().year_of_date(uow, company_id, period_from)
        if year is None:
            return []
        found: list[CloseBlocker] = [*await unposted(uow, self._rows, year, period_from, period_to)]
        # حساب معلق و واسط در میانهٔ سال می‌تواند مانده داشته باشد؛ فقط بستن سال آن را می‌سنجد
        return found


class FinalizationService:
    def __init__(self) -> None:
        self._calendar = CalendarRepository()
        self._rows = ClosingRepository()

    async def preview(self, uow: UnitOfWork, fiscal_year_id: UUID, through: date) -> FinalizeResult:
        """آنچه ثابت می‌شود و همهٔ موانع با پیوند به سندشان؛ بی نوشتن."""
        year = await self._year(uow, fiscal_year_id)
        self._in_range(year, through)
        if self._already(year, through):
            return self._result(year, through, 0, [], preview=True)
        days = await self._rows.temporary_by_day(uow, fiscal_year_id, year["company_id"], through)
        obstacles = await self._obstacles(uow, year, through)
        return self._result(year, through, sum(count for _, count in days), obstacles, preview=True)

    async def finalize_through(
        self,
        uow: UnitOfWork,
        fiscal_year_id: UUID,
        through: date,
        *,
        override_blockers: bool = False,
        reason: str | None = None,
    ) -> FinalizeResult:
        """همهٔ سندهای موقت تا `through` در یک تراکنش. بار دوم با همان تاریخ یا تاریخ پیش‌تر اثری ندارد."""
        forbid_assistant_actor(uow)
        year = await self._year(uow, fiscal_year_id)
        self._in_range(year, through)
        await lock_company(uow, year["company_id"], CompanyLock.CALENDAR)
        year = await self._rows.lock_year(uow, fiscal_year_id)  # سندی که در راه است یا پیش از این می‌نشیند یا رد می‌شود
        if self._already(year, through):
            return self._result(year, through, 0, [], preview=False)
        obstacles = await self._obstacles(uow, year, through)
        blocking = stopping(obstacles)
        if any(not item.can_override for item in blocking) or (blocking and not override_blockers):
            raise refuse(ErrorCode.LEDGER_FINALIZE_BLOCKED, obstacles)
        if blocking and reason is None:
            raise ProblemError(ErrorCode.LEDGER_REQUEST_REASON_REQUIRED)
        days = await self._rows.temporary_by_day(uow, fiscal_year_id, year["company_id"], through)
        total = 0
        for stop in _stops(days, through):
            total += await self._rows.finalize_through(uow, fiscal_year_id, stop)
        after = await self._year(uow, fiscal_year_id)
        result = self._result(year, through, total, obstacles, preview=False, head=after["chain_head_hash"])
        self._announce(uow, result, year["company_id"], reason, blocking)
        return result

    # ------------------------------------------------------------ موانع

    async def _obstacles(self, uow: UnitOfWork, year: RowMapping, through: date) -> list[ClosingObstacle]:
        company_id, year_id = year["company_id"], year["id"]
        first = year["start_date"] if year["finalized_through"] is None else year["finalized_through"] + _DAY
        found: list[ClosingObstacle] = []
        if through > (now := today()):
            found.append(ClosingObstacle.own("future_date", ref=day_fa(now), last_allowed=now.isoformat()))
        found += await self._opening(uow, year)
        if through == year["end_date"] and year["status"] in {"open", "closing"}:
            found.append(ClosingObstacle.own("year_not_closed", ref=year["name"], link=fiscal_year_link(year_id)))
        config = await config_of(uow, company_id)
        if config is not None and config["require_review_before_finalize"]:
            unreviewed = await self._rows.unreviewed(uow, year_id, company_id, through)
            if unreviewed is not None:
                link = _voucher_link(unreviewed, year_id, f"reviewed=false&date_to={through}")
                found.append(ClosingObstacle.own("not_reviewed", unreviewed.count, ref=_sample(unreviewed), link=link))
        found += await unposted(uow, self._rows, year, first, through, can_override=True)
        for name in sorted(installed_modules().names - {OWN}):
            hook = period_close_hook.bound(name)
            if hook is not None:
                theirs = await hook.blockers(uow, company_id, first, through)
                found += [ClosingObstacle.of(item, can_override=True) for item in theirs]
        if year["previous_year_id"] is not None and year["finalized_through"] is None:
            previous = await self._year(uow, year["previous_year_id"])
            if previous["status"] == "closed":
                found.append(ClosingObstacle.own("previous_year_reopen", ref=previous["name"], severity="warning"))
        return found

    async def _opening(self, uow: UnitOfWork, year: RowMapping) -> list[ClosingObstacle]:
        if year["opening_state"] != "pending":
            return []
        if year["previous_year_id"] is not None:
            link = fiscal_year_link(year["previous_year_id"])
            return [ClosingObstacle.own("opening_pending", ref=year["name"], link=link)]
        link = opening_link(year["id"])
        found = [ClosingObstacle.own("opening_pending", ref=year["name"], link=link)]
        balance = await self._rows.opening_balance(uow, year["id"], year["company_id"], OPENING_KEY)
        if balance:
            found.append(ClosingObstacle.own("opening_unbalanced", link=link, balance=format(balance, "f")))
        return found

    # ------------------------------------------------------------ درون سرویس

    async def _year(self, uow: UnitOfWork, fiscal_year_id: UUID) -> RowMapping:
        row = await self._calendar.year(uow, fiscal_year_id)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    @staticmethod
    def _in_range(year: RowMapping, through: date) -> None:
        if not year["start_date"] <= through <= year["end_date"]:
            raise refused("/through", ErrorCode.VALIDATION_RANGE)

    @staticmethod
    def _already(year: RowMapping, through: date) -> bool:
        return year["finalized_through"] is not None and through <= year["finalized_through"]

    @classmethod
    def _result(
        cls,
        year: RowMapping,
        through: date,
        vouchers: int,
        obstacles: list[ClosingObstacle],
        *,
        preview: bool,
        head: bytes | None = None,
    ) -> FinalizeResult:
        already = cls._already(year, through)
        last: int = year["last_permanent_no"]
        reached = year["finalized_through"] if already else through
        head = year["chain_head_hash"] if already else head
        return FinalizeResult(
            fiscal_year_id=year["id"],
            through=reached,
            previous_through=year["finalized_through"],
            preview=preview,
            vouchers=vouchers,
            from_permanent_no=last + 1 if vouchers else None,
            to_permanent_no=last + vouchers if vouchers else None,
            chain_head=head.hex() if head is not None and not preview else None,
            ready=not any(not item.can_override for item in stopping(obstacles)),
            obstacles=obstacles,
            message=_message(reached, vouchers, last, preview=preview, already=already),
        )

    @staticmethod
    def _announce(
        uow: UnitOfWork, result: FinalizeResult, company_id: UUID, reason: str | None, ignored: Sequence[ClosingObstacle]
    ) -> None:
        event = FiscalYearFinalized(
            fiscal_year_id=result.fiscal_year_id,
            through=result.through,
            from_permanent_no=result.from_permanent_no,
            to_permanent_no=result.to_permanent_no,
            chain_head=result.chain_head,
        )
        uow.record_event(
            event, aggregate_type="ledger.fiscal_year", aggregate_id=result.fiscal_year_id, company_id=company_id
        )
        details = {"ignored_blockers": [b.model_dump(mode="json") for b in ignored]} if ignored else {}
        audited(
            uow,
            "ledger.fiscal_year.finalized",
            result.fiscal_year_id,
            company_id,
            changes={"finalized_through": (result.previous_through, result.through)},
            reason=reason,
            vouchers=result.vouchers,
            from_permanent_no=result.from_permanent_no,
            to_permanent_no=result.to_permanent_no,
            chain_head=result.chain_head,
            **details,
        )


async def unposted(
    uow: UnitOfWork, rows: ClosingRepository, year: RowMapping, first: date, last: date, *, can_override: bool = True
) -> list[ClosingObstacle]:
    """کارهای خود دفتر کل که پس از قطعی یا بسته شدن این بازه دیگر جایی برای ثبت ندارند.

    برگشت تسعیر هرگز نادیده گرفته نمی‌شود: بی آن، سود یا زیان تسعیر در دورهٔ بعد دو بار حساب می‌شود و پس از قطعی شدن راه اصلاح ندارد.
    """
    company_id, year_id = year["company_id"], year["id"]
    found: list[ClosingObstacle] = []
    for reversal in await rows.due_reversals(uow, company_id, last):
        if reversal["reversal_date"] >= first:
            link, on = fx_link(reversal["period_id"]), reversal["reversal_date"]
            found.append(ClosingObstacle.own("fx_reversal_pending", ref=day_fa(on), link=link, date=on.isoformat()))
    window = f"date_from={first}&date_to={last}"
    drafts = {"draft_pending": False, "approval_pending": True}
    for code, waiting in drafts.items():
        pending = await rows.drafts(uow, company_id, first, last, waiting=waiting)
        if pending is not None:
            status = "pending_approval" if waiting else "editing"
            link = _voucher_link(pending, year_id, f"status={status}&{window}")
            found.append(
                ClosingObstacle.own(code, pending.count, ref=_sample(pending), link=link, can_override=can_override)
            )
    due = await rows.due_patterns(uow, company_id, last)
    if due is not None:
        found.append(
            ClosingObstacle.own("recurring_due", due[0], ref=due[1], link=recurring_link(), can_override=can_override)
        )
    return found


def _voucher_link(found: Found, fiscal_year_id: UUID, query: str) -> str:
    """پیوند به خود سند وقتی یکی است، وگرنه به فهرست همان سندها."""
    return journal_link(found.id) if found.count == 1 else journals_link(fiscal_year_id, query)


def _sample(found: Found) -> str:
    return f"{day_fa(found.on)}: {found.text}" if found.text else day_fa(found.on)


def _stops(days: Sequence[tuple[date, int]], through: date) -> list[date]:
    """روزهایی که قطعی‌کردن تا آن‌ها پیش می‌رود؛ هر تکه حدود `CHUNK` سند و آخری همیشه `through`.

    یک روز تکه نمی‌شود. بازه‌ای که از سقف بگذرد رد می‌شود و خطا آخرین روزی را می‌گوید که در یک درخواست جا می‌شود.
    """
    total = sum(count for _, count in days)
    if total > MAX_VOUCHERS and len(days) > 1:
        fits, last = 0, days[0][0]
        for day, count in days:
            if fits and fits + count > MAX_VOUCHERS:
                break
            fits, last = fits + count, day
        params = {"max": MAX_VOUCHERS, "count": total, "through": last}
        raise ProblemError(ErrorCode.LEDGER_FINALIZE_TOO_MANY, params=params)
    stops: list[date] = []
    size, before = 0, None
    for day, count in days:
        if before is not None and size + count > CHUNK:
            stops.append(before)
            size = 0
        size, before = size + count, day
    return [*stops, through]


def _message(through: date, vouchers: int, last: int, *, preview: bool, already: bool) -> LocalText:
    day = day_fa(through)
    if already:
        return LocalText(
            fa=f"دفتر تا {day} پیش از این قطعی شده است.", en=f"The books are already final through {through}."
        )
    if not vouchers:
        ending = "می‌شود" if preview else "شد"
        return LocalText(
            fa=f"سند موقتی تا {day} نیست. فقط ثبت سند تا این روز بسته {ending} و این کار برگشت ندارد.",
            en=f"No temporary voucher exists through {through}. Only posting up to that day "
            f"{'will be' if preview else 'was'} closed, and this cannot be undone.",
        )
    first, final = count_fa(last + 1), count_fa(last + vouchers)
    if preview:
        return LocalText(
            fa=f"{count_fa(vouchers)} سند موقت تا {day} شمارهٔ دائم {first} تا {final} می‌گیرد. این کار برگشت ندارد: "
            "این سندها دیگر باطل نمی‌شوند و تا این روز سند تازه‌ای ثبت نمی‌شود.",
            en=f"{vouchers} temporary vouchers through {through} get the permanent numbers {last + 1} to "
            f"{last + vouchers}. This cannot be undone: they can no longer be voided and nothing new can be posted "
            "up to that day.",
        )
    return LocalText(
        fa=f"{count_fa(vouchers)} سند تا {day} با شمارهٔ دائم {first} تا {final} قطعی شد.",
        en=f"{vouchers} vouchers through {through} are final, with the permanent numbers {last + 1} to "
        f"{last + vouchers}.",
    )
