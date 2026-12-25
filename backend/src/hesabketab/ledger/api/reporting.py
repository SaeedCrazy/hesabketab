"""پایهٔ مشترک همهٔ گزارش‌های دفتر کل: بازه، دامنهٔ کاربر، لحظهٔ داده و یادداشت‌ها (برنامهٔ فاز ۱، S12).

هر گزارش در یک تراکنش REPORT با `REPEATABLE READ` خوانده می‌شود، پس همهٔ عددهایش مال یک لحظه‌اند. هر پاسخ `basis` دارد:
مال کدام شرکت و بازه است، چه سندهایی را شمرده و چه چیزی معنی عددهایش را عوض می‌کند. دستیار هم از همین سرویس‌ها می‌خواند و
راه جدایی ندارد (۰۳ §۵-۱۸).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID

from pydantic import Field, JsonValue
from sqlalchemy import RowMapping

from hesabketab.contracts.dto import Dto
from hesabketab.core.api import MyBranch, MyCompany, WorkplaceService
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeFilter, ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.ledger.api.access import today
from hesabketab.ledger.domain.report_notices import NOTICES, NoticeCode, Severity, notice_text
from hesabketab.ledger.infra.balances import REPORT_EXPORT, REPORT_READ, Selection
from hesabketab.ledger.infra.calendar import CalendarRepository
from hesabketab.ledger.infra.reports import ReportRepository

__all__ = [
    "PageRequest",
    "ReportBasis",
    "ReportNotice",
    "ReportRange",
    "TwoWayPage",
]  # بقیه فقط برای گزارش‌های همین ماژول است

_calendar = CalendarRepository()
_reports = ReportRepository()
_workplaces = WorkplaceService()
_ONE_DAY: Final = timedelta(days=1)


class ReportNotice(Dto):
    code: NoticeCode
    severity: Severity
    message: str = Field(description="Ready to show, in the language of the reader.")
    params: dict[str, JsonValue] = Field(default_factory=dict)


class ReportBasis(Dto):
    """What the numbers of a report are made of. Show it together with the numbers."""

    as_of: datetime = Field(description="Moment of the data. All numbers of the report belong to this moment.")
    company_id: UUID
    company_name: str
    fiscal_year_id: UUID
    fiscal_year_code: str
    from_date: date
    to_date: date
    counted_through: date | None = Field(
        description="Last day that is counted: earlier than `to_date` when only permanent vouchers are asked."
    )
    currency: str = Field(description="Every amount of the report is in this currency.")
    finalized_through: date | None = Field(description="Vouchers through this day are permanent.")
    permanent_only: bool
    include_closing: bool
    include_voided: bool
    scope_limited: bool = Field(description="You see only some branches or cost centres of this company.")
    balances_checked_at: datetime | None = Field(description="When stored balances last matched the vouchers.")
    notices: list[ReportNotice]


@dataclass(frozen=True, slots=True)
class ReportRange:
    """آنچه کاربر خواسته است. `to` خالی یعنی امروز و `since` خالی یعنی آغاز همان سال مالی."""

    company_id: UUID
    since: date | None = None
    to: date | None = None
    permanent_only: bool = False
    include_closing: bool = False
    include_voided: bool = False
    exporting: bool = False

    @property
    def permissions(self) -> tuple[str, ...]:
        """دیدن یک شعبه و گرفتن فایل شعبه‌ای دیگر دو مجوز جداست؛ فایل فقط بخش مشترک را دارد."""
        return (REPORT_READ, REPORT_EXPORT) if self.exporting else (REPORT_READ,)


@dataclass(slots=True)
class Frame:
    """یک گزارش باز: شرکت، سال، دوره‌ها، دامنهٔ کاربر و یادداشت‌هایی که تا این‌جا جمع شده."""

    asked: ReportRange
    since: date
    to: date
    as_of: datetime
    company: MyCompany
    year: RowMapping
    periods: list[RowMapping]
    limited: bool
    cost_center: str | None
    checked_at: datetime | None
    from_lines: bool
    locale: str
    notices: list[ReportNotice] = field(default_factory=list)

    @property
    def company_id(self) -> UUID:
        return self.company.id

    @property
    def currency(self) -> str:
        found: str = self.year["base_currency"]
        return found

    @property
    def counted_through(self) -> date:
        """همهٔ سندهای تا `finalized_through` قطعی یا باطل‌اند و پس از آن هیچ سند قطعی نیست.

        پس «فقط قطعی» یک برش تاریخ است و سطل‌ها همچنان به کار می‌آیند (ADR 0022).
        """
        if not self.asked.permanent_only:
            return self.to
        through: date = self.year["finalized_through"] or self.year["start_date"] - _ONE_DAY
        return min(self.to, through)

    def note(self, code: NoticeCode, **params: Any) -> None:
        """یادداشت با همین پارامترها دو بار نمی‌آید."""
        shown = {name: _plain(value) for name, value in params.items()}
        notice = ReportNotice(
            code=code,
            severity=NOTICES[code].severity,
            message=notice_text(code, params, self.locale),
            params=shown,
        )
        if notice not in self.notices:
            self.notices.append(notice)

    def selection(self, **choices: Any) -> Selection:
        options: dict[str, Any] = {
            "include_closing": self.asked.include_closing,
            "include_voided": self.asked.include_voided,
            "cost_center": self.cost_center,
            "from_lines": self.from_lines,
            "permissions": self.asked.permissions,
        }
        return Selection(
            company_id=self.company_id,
            year_id=self.year["id"],
            year_start=self.year["start_date"],
            since=self.since,
            to=self.counted_through,
            **(options | choices),
        )

    def basis(self) -> ReportBasis:
        counted = self.counted_through
        return ReportBasis(
            as_of=self.as_of,
            company_id=self.company.id,
            company_name=self.company.name,
            fiscal_year_id=self.year["id"],
            fiscal_year_code=self.year["code"],
            from_date=self.since,
            to_date=self.to,
            counted_through=counted if counted >= self.year["start_date"] else None,
            currency=self.currency,
            finalized_through=self.year["finalized_through"],
            permanent_only=self.asked.permanent_only,
            include_closing=self.asked.include_closing,
            include_voided=self.asked.include_voided,
            scope_limited=self.limited,
            balances_checked_at=self.checked_at,
            notices=sorted(self.notices, key=lambda n: _ORDER[n.severity]),
        )


_ORDER: Final[dict[Severity, int]] = {"error": 0, "warning": 1, "info": 2}


def _plain(value: Any) -> JsonValue:
    return value if isinstance(value, int) else str(value)


async def reach(
    uow: UnitOfWork, company_id: UUID, permissions: Collection[str] = (REPORT_READ,), *, whole: bool = False
) -> tuple[MyCompany, bool]:
    """شرکتی که کاربر گزارش‌هایش را می‌بیند، و این‌که آیا فقط بخشی از آن را می‌بیند.

    شرکت کسب‌وکار دیگر یا شرکتی که کاربر در آن مجوز گزارش ندارد ۴۰۴ است. `whole`: گزارشی که نیمه‌اش بی‌معناست (صورت مالی،
    دفتر قانونی)؛ کاربر یک شعبه برایش ۴۰۳ با توضیح روشن می‌گیرد.
    """
    scopes = [await current_authorizer().scope_filter(uow, permission) for permission in permissions]
    for scope in scopes:
        if not any(company_id in grant.get("company_id", {company_id}) for grant in scope.grants):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    stmt = (await _workplaces.companies(uow)).subquery()
    row = (await uow.session.execute(stmt.select().where(stmt.c.id == company_id))).mappings().one_or_none()
    if row is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    limited = not all(covers(scope, company_id) for scope in scopes)
    if limited and whole:
        raise ProblemError(ErrorCode.LEDGER_REPORT_COMPANY_SCOPE_REQUIRED)
    return MyCompany(**row), limited


def covers(scope: ScopeFilter, company_id: UUID) -> bool:
    """مجوز همهٔ شعبه‌ها و مرکزهای هزینهٔ این شرکت را دارد."""
    return scope.allows(ScopeRef(company_id=company_id))


async def open_frame(uow: UnitOfWork, asked: ReportRange, *, whole: bool = False, from_buckets: bool = False) -> Frame:
    """بررسی دسترسی و بازه، و یادداشت‌هایی که در همهٔ گزارش‌ها یکی است. بازهٔ بیش از یک سال مالی رد می‌شود.

    `from_buckets`: گزارشی که همیشه از سطل‌ها می‌خواند (صورت مالی)؛ اگر سطل‌ها نادرست باشند خطای آشکار می‌گیرد.
    """
    company, limited = await reach(uow, asked.company_id, asked.permissions, whole=whole)
    year, since, to = await _range(uow, asked)
    check = await _reports.last_check(uow, year["id"], "balance_buckets")
    broken = check is not None and check["status"] == "violation"
    frame = Frame(
        asked=asked,
        since=since,
        to=to,
        as_of=await _reports.now(uow),
        company=company,
        year=year,
        periods=await _calendar.periods(uow, [year["id"]]),
        limited=limited,
        cost_center=await _reports.cost_center_slot(uow),
        checked_at=check["finished_at"] if check is not None and not broken else None,
        from_lines=broken,
        locale=uow.ctx.locale,
    )
    await _common_notes(uow, frame)
    if broken:
        frame.note("buckets_broken_used" if from_buckets else "buckets_broken")
    elif frame.checked_at is None:
        frame.note("buckets_unverified")
    return frame


async def _range(uow: UnitOfWork, asked: ReportRange) -> tuple[RowMapping, date, date]:
    if asked.since is not None and asked.to is not None and asked.since > asked.to:
        raise ProblemError(ErrorCode.LEDGER_REPORT_INVALID_RANGE)
    if on := asked.to or asked.since:
        year = await _calendar.year_of_date(uow, asked.company_id, on)
        if year is None:
            raise ProblemError(ErrorCode.LEDGER_FISCAL_YEAR_NOT_FOUND_FOR_DATE)
    else:  # سال امروز، وگرنه آخرین سالی که ساخته شده
        year = await _calendar.year_of_date(uow, asked.company_id, today()) or await _calendar.last_year(
            uow, asked.company_id
        )
        if year is None:
            raise ProblemError(ErrorCode.LEDGER_FISCAL_YEAR_NOT_FOUND_FOR_DATE)
    since = asked.since or year["start_date"]
    to = asked.to or min(max(today(), since), year["end_date"])
    if since < year["start_date"] or to > year["end_date"]:
        raise ProblemError(ErrorCode.LEDGER_REPORT_INVALID_RANGE)
    return year, since, to


async def _common_notes(uow: UnitOfWork, frame: Frame) -> None:
    asked, year = frame.asked, frame.year
    if frame.company.kind == "rehearsal":
        frame.note("rehearsal_company")
    if frame.limited:
        frame.note("scope_limited")
    if not asked.permanent_only:
        if await _reports.has_temporary(uow, frame.company_id, year["id"], frame.to):
            frame.note("temporary_included")
    elif frame.counted_through < year["start_date"]:
        frame.note("nothing_permanent")
    elif frame.counted_through < frame.to:
        frame.note("permanent_through", day=frame.counted_through)
    else:
        frame.note("permanent_only")
    if year["opening_state"] == "pending":
        frame.note("opening_pending")
    if frame.to == year["end_date"]:
        frame.note("closing_included" if asked.include_closing else "closing_excluded")
    if asked.include_voided:
        frame.note("voided_included")


async def branch_names(uow: UnitOfWork, company_id: UUID) -> dict[UUID, MyBranch]:
    """شعبه‌هایی که کاربر می‌تواند نامشان را ببیند."""
    stmt = (await _workplaces.branches(uow)).subquery()
    rows = (await uow.session.execute(stmt.select().where(stmt.c.company_id == company_id))).mappings()
    return {row["id"]: MyBranch(**row) for row in rows}


async def dimension_filter(uow: UnitOfWork, value_ids: Collection[UUID]) -> dict[str, list[UUID]]:
    """صافی تفصیلی: چند مقدار از یک نوع با «یا» و نوع‌های جدا با «و» می‌آیند. ادغام‌شده‌ها با مقصدشان‌اند."""
    families = await _reports.families(uow, value_ids)
    if len(families) != len(set(value_ids)):
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    found: dict[str, list[UUID]] = {}
    for family in families.values():
        found[family.slot] = sorted({*found.get(family.slot, ()), *family.members})
    return found


class Seal(Protocol):
    def __call__(self, at: tuple[Any, ...], *, backward: bool) -> str: ...


@dataclass(frozen=True, slots=True)
class PageRequest:
    """یک صفحه از گزارش بلند. `at` جای یک ردیف است و `backward` یعنی صفحهٔ پیش از آن.

    `seal` جای ردیف را به cursor امضاشده تبدیل می‌کند؛ مسیر HTTP آن را می‌دهد و خوانندهٔ درونی به آن نیازی ندارد.
    """

    limit: int = 50
    at: tuple[Any, ...] | None = None
    backward: bool = False
    seal: Seal | None = None

    def two_way[T](self, found: Sequence[T], place: Callable[[T], tuple[Any, ...]]) -> tuple[list[T], TwoWayPage]:
        """`found` تا یک ردیف بیش از صفحه، در ترتیب خواندن همان جهت. ردیف‌ها همیشه در ترتیب گزارش برمی‌گردند."""
        rows = list(found[: self.limit])
        more = len(found) > self.limit
        if self.backward:
            rows.reverse()
        earlier, later = (more, self.at is not None) if self.backward else (self.at is not None, more)
        return rows, TwoWayPage(
            limit=self.limit,
            previous_cursor=self.seal(place(rows[0]), backward=True) if rows and earlier and self.seal else None,
            next_cursor=self.seal(place(rows[-1]), backward=False) if rows and later and self.seal else None,
        )


class TwoWayPage(Dto):
    limit: int
    previous_cursor: str | None = Field(description="Send it as `cursor` for the page before this one.")
    next_cursor: str | None = Field(description="Send it as `cursor` for the page after this one.")
