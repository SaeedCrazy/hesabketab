"""شماره‌گذاری بی‌فاصله (۰۲ §۵.۸): تخصیص در تراکنش ثبت سند، سری دستگاه، بازهٔ رزروی، کسری و ابطال.

`NumberingService` را ماژول‌ها درون فرمان خودشان صدا می‌زنند و مجوز سند را پیش‌تر سنجیده‌اند؛ `SeriesService` کار مدیر
سری‌هاست و مجوز و دامنه را خودش می‌سنجد. عدد را فقط توابع `core.number_*` می‌دهند.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import date
from typing import Annotated, Any, Self
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, Field, StrictBool, StrictInt
from sqlalchemy import Select

from hesabketab.contracts.dto import Dto, IsoDate
from hesabketab.contracts.events.core import NumberReservationClosed
from hesabketab.core.api.authz import ScopeColumns, ScopedQuery
from hesabketab.core.domain.labels import one_line
from hesabketab.core.domain.numbering import (
    PREFIX_PATTERN,
    Allocation,
    Codes,
    ResetPolicy,
    SeriesScope,
    bake_pattern,
    formatted_matches,
    issued_text_regex,
    pattern_problem,
    period_key,
    period_matches,
    render_number,
    render_template,
    tokens_of,
)
from hesabketab.core.infra.numbering import GapRow, NumberedWrite, NumberingRepository, ReservationRow, SeriesRow
from hesabketab.core.infra.tables_numbering import NUMBER_SERIES
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.ports import FiscalYearRef, fiscal_year_lookup
from hesabketab.kernel.text.normalize import fa_normalize_text

__all__ = [
    "AllocatedNumber",
    "Allocation",
    "GapRow",
    "NumberGapsOut",
    "NumberedWrite",
    "NumberingService",
    "Reservation",
    "ReservationCloseIn",
    "ReservationIn",
    "ReservationOut",
    "ResetPolicy",
    "SeriesIn",
    "SeriesOut",
    "SeriesPatch",
    "SeriesPreviewOut",
    "SeriesScope",
    "SeriesService",
    "SeriesSpec",
    "SeriesVoidIn",
    "SeriesVoidOut",
]

READ = "core.numbering.read"
MANAGE = "core.numbering.manage"
_SERIES = ScopedQuery(READ, ScopeColumns(company_id=NUMBER_SERIES.c.company_id, branch_id=NUMBER_SERIES.c.branch_id))
RESERVE = "core.numbering.reserve"
VOID = "core.numbering.void"

MAX_RANGE = (
    10_000  # بستن بازه برای هر شماره یک ردیف می‌نویسد و باید با فاصلهٔ زیاد در مهلت یک درخواست (۱۵ ثانیه) تمام شود
)
MAX_GAPS = 1_000
_DEVICE_CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,15}")
_IDENTITY = ("doc_type", "scope", "device_id", "allocation")  # آنچه هیچ ویرایش مجازی عوضش نمی‌کند

type Reservation = ReservationRow


@dataclass(frozen=True, slots=True)
class AllocatedNumber:
    number_id: UUID  # سند همین را با FK به core.number_issued نگه می‌دارد
    series_id: UUID
    period_key: str
    value: int
    formatted: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SeriesSpec:
    """سری‌ای که یک ماژول هنگام ساخت شرکت یا ثبت دستگاه می‌خواهد."""

    company_id: UUID
    code: str
    name: str
    doc_type: str
    pattern: str
    prefix: str = ""
    scope: SeriesScope = SeriesScope.COMPANY
    branch_id: UUID | None = None
    device_id: UUID | None = None
    device_code: str | None = None  # کد کوتاهی که جای {device} درون الگو می‌نشیند، مثل کد پایانه
    allocation: Allocation = Allocation.SERVER
    reset_policy: ResetPolicy = ResetPolicy.FISCAL_YEAR
    start_value: int = 1
    is_default: bool = True


# ---------------------------------------------------------------- سرویس ماژول‌ها


class NumberingService:
    def __init__(self) -> None:
        self._numbers = NumberingRepository()

    async def allocate(
        self,
        uow: UnitOfWork,
        *,
        company_id: UUID,
        doc_type: str,
        doc_id: UUID,
        doc_date: date,
        branch_id: UUID | None = None,
        device_id: UUID | None = None,
        series_id: UUID | None = None,
        write: NumberedWrite | None = None,
    ) -> AllocatedNumber:
        """شمارهٔ بعدی سری در همین تراکنش. `doc_date` تاریخ کاری سند (تقویم تهران) است، نه ساعت سرور.

        `write` تابع SQL خود سند است: شماره و سند با یک رفت‌وبرگشت نوشته می‌شوند و قفل شمارنده کوتاه‌تر می‌ماند.

        درست پیش از پایان فرمان صدا زده شود: ردیف شمارنده تا commit قفل می‌ماند و سندهای هم‌زمان همین سری صف می‌کشند.
        تراکنشی که برگردد شماره‌ای مصرف نکرده است.
        """
        if series_id is not None:
            series = await self._numbers.get(uow, series_id)
            fits = series is not None and series.company_id == company_id
            fits = fits and series is not None and series.branch_id in {None, branch_id}
        else:
            series = await self._numbers.default_for(
                uow, company_id=company_id, doc_type=doc_type, branch_id=branch_id, device_id=device_id
            )
            fits = series is not None
        if series is None or not fits:
            raise ProblemError(ErrorCode.NUMBERING_SERIES_NOT_FOUND)
        if series.allocation is not Allocation.SERVER:
            raise ProblemError(ErrorCode.NUMBERING_ALLOCATION_MODE)
        key, template = await self._period(uow, series, doc_date)
        issued = await self._numbers.next(uow, series.id, key, template, doc_type, doc_id, write)
        return AllocatedNumber(issued.number_id, series.id, key, issued.value, issued.formatted)

    async def preview(self, uow: UnitOfWork, series_id: UUID, doc_date: date) -> str:
        """متن شمارهٔ بعدی در این لحظه، بی تخصیص؛ سند هم‌زمان ممکن است همان را بگیرد."""
        _, _, formatted = await self.next_number(uow, await self._series(uow, series_id), doc_date)
        return formatted

    async def next_number(self, uow: UnitOfWork, series: SeriesRow, doc_date: date) -> tuple[str, int, str]:
        key, template = await self._period(uow, series, doc_date)
        value = await self._numbers.next_value(uow, series, key)
        return key, value, render_number(template, value)

    # ------------------------------------------------------------ دستگاه و بازهٔ رزروی

    async def record_device_number(
        self,
        uow: UnitOfWork,
        *,
        series_id: UUID,
        period_key: str,
        value: int,
        formatted: str,
        doc_type: str,
        doc_id: UUID,
        device_id: UUID,
        reservation_id: UUID | None = None,
    ) -> UUID:
        """شماره‌ای که دستگاه آفلاین چاپ کرده است. متن چاپ‌شده شمارهٔ قانونی فاکتور است، پس باید همان عدد باشد."""
        series = await self._series(uow, series_id)
        self._check_period(series, period_key)
        if not formatted_matches(series.pattern, series.codes, period_key, value, formatted):
            raise ProblemError(ErrorCode.NUMBERING_FORMAT_MISMATCH)
        return await self._numbers.record_external(
            uow,
            series_id=series_id,
            period_key=period_key,
            value=value,
            formatted=formatted,
            doc_type=doc_type,
            doc_id=doc_id,
            device_id=device_id,
            reservation_id=reservation_id,
        )

    async def reserve_range(
        self, uow: UnitOfWork, *, series_id: UUID, device_id: UUID, period_key: str, size: int
    ) -> Reservation:
        """بازه‌ای پیوسته (حداکثر `MAX_RANGE` شماره) از سری برای یک دستگاه فعال همان شرکت و شعبه."""
        _check_size(size)
        series = await self._series(uow, series_id)
        self._check_period(series, period_key)
        await self._check_device(uow, device_id, series.company_id, series.branch_id)
        reservation = await self._numbers.reserve(uow, series_id, period_key, device_id, size)
        details = {
            "reservation_id": str(reservation.id),
            "device_id": str(device_id),
            "period_key": period_key,
            "range": [reservation.range_start, reservation.range_end],
        }
        _audit(uow, "core.number.reserve", series, details)
        return reservation

    async def close_reservation(self, uow: UnitOfWork, reservation_id: UUID, reason: str) -> int:
        """بازه را می‌بندد و شماره‌های مصرف‌نشده‌اش را باطل می‌کند؛ شمار باطل‌شده‌ها برمی‌گردد."""
        reservation = await self._numbers.reservation(uow, reservation_id)
        if reservation is None:
            raise ProblemError(ErrorCode.NUMBERING_RESERVATION_INVALID)
        series = await self._series(uow, reservation["series_id"])
        voided = await self._numbers.close_reservation(uow, reservation_id, _reason(reason))
        details = {
            "reservation_id": str(reservation_id),
            "period_key": reservation["period_key"],
            "range": [reservation["range_start"], reservation["range_end"]],
            "voided_count": voided,
        }
        _audit(uow, "core.number.reservation_close", series, details, reason)
        uow.record_event(
            NumberReservationClosed(reservation_id=reservation_id, series_id=series.id, voided_count=voided),
            aggregate_type="core.number_reservation",
            aggregate_id=reservation_id,
            company_id=series.company_id,
        )
        return voided

    async def void(self, uow: UnitOfWork, *, series_id: UUID, period_key: str, value: int, reason: str) -> UUID:
        """شمارهٔ گم‌شدهٔ دستگاه را با دلیل می‌بندد. شمارهٔ سری سرور هرگز باطل نمی‌شود، چون هرگز گم نمی‌شود."""
        series = await self._series(uow, series_id)
        self._check_period(series, period_key)
        number_id = await self._numbers.void(uow, series_id, period_key, value, _reason(reason))
        _audit(uow, "core.number.void", series, {"period_key": period_key, "range": [value, value]}, reason)
        return number_id

    async def void_range(
        self, uow: UnitOfWork, *, series_id: UUID, period_key: str, first: int, last: int, reason: str
    ) -> int:
        """بازه‌ای از شماره‌های گم‌شده را می‌بندد؛ بازهٔ بلندتر از `MAX_RANGE` در چند فراخوانی."""
        _check_size(last - first + 1)
        series = await self._series(uow, series_id)
        self._check_period(series, period_key)
        count = await self._numbers.void_range(uow, series_id, period_key, first, last, _reason(reason))
        _audit(uow, "core.number.void", series, {"period_key": period_key, "range": [first, last]}, reason)
        return count

    async def gaps(self, uow: UnitOfWork, series_id: UUID, period_key: str) -> list[int]:
        """هر شمارهٔ بی‌حساب. برای کسری بزرگ `gap_ranges` بهتر است: یک ردیف برای هر بازه."""
        return await self._numbers.gaps(uow, series_id, period_key)

    async def gap_ranges(self, uow: UnitOfWork, series_id: UUID, period_key: str) -> list[GapRow]:
        return await self._numbers.gap_ranges(uow, series_id, period_key)

    # ------------------------------------------------------------ ساخت سری

    async def ensure_series(self, uow: UnitOfWork, spec: SeriesSpec) -> UUID:
        """سری با این کد را می‌سازد یا همان را برمی‌گرداند؛ تکرار بی‌خطر است و هر ویرایش مجاز کاربر می‌ماند.

        سری موجود با نوع سند، دامنه، دستگاه، روش تخصیص و (در سری شعبه) شعبه شناخته می‌شود؛ مقدار شروع، دورهٔ بازنشانی، نام
        و الگو مال کاربر است و دستگاه هم شاید به شعبهٔ دیگری رفته باشد. سری هم‌کد با هویت دیگر خطاست. اگر کاربر پیش‌تر
        پیش‌فرض دیگری برای این سند دارد، سری تازه پیش‌فرض نمی‌شود.
        """
        existing = await self._numbers.by_code(uow, spec.company_id, spec.code)
        if existing is None:
            values = await self.series_values(uow, spec)
            for candidate in (values, values | {"is_default": False}):
                created = await self._numbers.insert_missing(uow, candidate)
                if created is not None:
                    _created(uow, created, candidate)
                    return created
                existing = await self._numbers.by_code(uow, spec.company_id, spec.code)
                if existing is not None:  # درخواست هم‌زمانی همین کد را ساخت
                    break
        if existing is not None:
            if not _is_same_series(existing, spec):
                raise ProblemError(ErrorCode.NUMBERING_SERIES_TAKEN)
            return existing.id
        # نه کد گرفته است و نه پیش‌فرض بودن مانع است: الگوی همین دستگاه را سری دیگری دارد
        raise ProblemError(ErrorCode.NUMBERING_PATTERN_TAKEN)

    async def series_values(self, uow: UnitOfWork, spec: SeriesSpec) -> dict[str, Any]:
        """ستون‌های سری تازه پس از سنجش جای آن، پیشوند و الگو."""
        if re.fullmatch(PREFIX_PATTERN, spec.prefix) is None:
            raise _refused("/prefix", ErrorCode.VALIDATION_INVALID)
        branch_id = spec.branch_id
        if spec.scope is SeriesScope.DEVICE and spec.device_id is not None:
            place = await self._check_device(uow, spec.device_id, spec.company_id, branch_id)
            branch_id = branch_id or place
        codes = await self._numbers.codes(uow, spec.company_id, branch_id)
        if codes is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        values = {k: v for k, v in asdict(spec).items() if k != "device_code"} | {"branch_id": branch_id}
        values["name"] = fa_normalize_text(spec.name)
        values["pattern"] = _checked_pattern(spec, Codes(spec.prefix, *codes))
        if spec.scope is SeriesScope.DEVICE:
            await self._check_device_pattern(uow, spec, values["pattern"])
        return values

    # ------------------------------------------------------------ درونی

    async def _series(self, uow: UnitOfWork, series_id: UUID) -> SeriesRow:
        series = await self._numbers.get(uow, series_id)
        if series is None:
            raise ProblemError(ErrorCode.NUMBERING_SERIES_NOT_FOUND)
        return series

    async def _period(self, uow: UnitOfWork, series: SeriesRow, doc_date: date) -> tuple[str, str]:
        """کلید دوره و قالب این تاریخ. نبود سال مالی پیش از هر قفلی گفته می‌شود."""
        year: FiscalYearRef | None = None
        if series.reset_policy is ResetPolicy.FISCAL_YEAR or "fy" in tokens_of(series.pattern):
            year = await fiscal_year_lookup.get().for_date(uow, series.company_id, doc_date)
            if year is None:
                raise ProblemError(ErrorCode.NUMBERING_FISCAL_YEAR_NOT_FOUND, params={"date": doc_date})
        key = period_key(series.reset_policy, doc_date, year.id if year else None)
        return key, render_template(series.pattern, series.codes, doc_date, year.code if year else None)

    @staticmethod
    def _check_period(series: SeriesRow, key: str) -> None:
        if not period_matches(series.reset_policy, key):
            raise _refused("/period_key", ErrorCode.VALIDATION_INVALID)

    async def _check_device(
        self, uow: UnitOfWork, device_id: UUID, company_id: UUID, branch_id: UUID | None
    ) -> UUID | None:
        """شعبهٔ دستگاه، اگر دستگاه همین شرکت و شعبه باشد."""
        place = await self._numbers.device_place(uow, device_id)
        if place is None or place[0] != company_id or (branch_id is not None and place[1] != branch_id):
            raise ProblemError(ErrorCode.NUMBERING_DEVICE_MISMATCH)
        return place[1]

    async def _check_device_pattern(self, uow: UnitOfWork, spec: SeriesSpec, pattern: str) -> None:
        """نمایهٔ یکتا فقط الگوی یکسان را می‌گیرد؛ `K-{seq}` و `K-{seq:4}` از ۱۰۰۰ به بعد یک شماره می‌سازند."""
        taken = await self._numbers.device_pattern_owner(uow, spec.company_id, spec.doc_type, pattern)
        if taken is not None and taken != spec.code:
            raise ProblemError(ErrorCode.NUMBERING_PATTERN_TAKEN)


# ---------------------------------------------------------------- ورودی و خروجی HTTP


Name = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(one_line)]
SeriesCode = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.-]{0,62}$")]
DocType = Annotated[str, Field(max_length=120, pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")]
Pattern = Annotated[
    str,
    Field(
        min_length=1,
        max_length=80,
        description="Fixed text with one `{seq}` or `{seq:N}` (N digits) and any of "
        "`{prefix}`, `{company}`, `{branch}`, `{device}`, `{fy}`, `{jy}`, `{jy2}`, `{jm}`, `{gy}`.",
    ),
]
Prefix = Annotated[
    str, Field(max_length=20, pattern=PREFIX_PATTERN, description="Letters, Latin digits and ASCII signs, no spaces.")
]
PositiveInt = Annotated[StrictInt, Field(ge=1, le=10**15 - 1)]
PeriodKey = Annotated[
    str, Field(pattern=r"^(all|fy:[0-9a-f-]{36}|jy:[0-9]{4}|jm:[0-9]{4}-(0[1-9]|1[0-2]))$", max_length=40)
]
Reason = Annotated[str, Field(min_length=5, max_length=500)]
BusinessDate = Annotated[IsoDate, Field(description="Business date that chooses the numbering period.")]


class SeriesIn(Dto):
    company_id: UUID
    code: SeriesCode
    name: Name
    doc_type: DocType
    pattern: Pattern
    prefix: Prefix = ""
    scope: SeriesScope = SeriesScope.COMPANY
    branch_id: UUID | None = None
    device_id: UUID | None = None
    device_code: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,15}$")] | None = Field(
        default=None, description="Short code that replaces `{device}` in the pattern of a device series."
    )
    allocation: Allocation = Allocation.SERVER
    reset_policy: ResetPolicy = ResetPolicy.FISCAL_YEAR
    start_value: PositiveInt = 1
    is_default: StrictBool = Field(
        default=True, description="Replaces the current default series of the same document."
    )


class SeriesPatch(Dto):
    """`reset_policy` و `start_value` فقط تا پیش از نخستین شماره عوض می‌شوند."""

    name: Name | None = None
    pattern: Pattern | None = None
    prefix: Prefix | None = None
    reset_policy: ResetPolicy | None = None
    start_value: PositiveInt | None = None
    is_default: StrictBool | None = None
    is_active: StrictBool | None = None


class SeriesOut(Dto):
    id: UUID
    company_id: UUID
    code: str
    name: str
    doc_type: str
    scope: SeriesScope
    branch_id: UUID | None
    device_id: UUID | None
    allocation: Allocation
    pattern: str
    prefix: str
    reset_policy: ResetPolicy
    start_value: int
    is_default: bool
    is_active: bool
    created_at: AwareDatetime
    updated_at: AwareDatetime
    row_version: int

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class SeriesPreviewOut(Dto):
    period_key: str
    value: int
    formatted: str


class NumberGapOut(Dto):
    first: int
    last: int


class ReservationOut(Dto):
    id: UUID
    series_id: UUID
    period_key: str
    device_id: UUID
    range_start: int
    range_end: int
    status: str
    reserved_by: UUID | None
    reserved_at: AwareDatetime
    closed_at: AwareDatetime | None
    close_reason: str | None

    @classmethod
    def from_row(cls, row: Mapping[Any, Any]) -> Self:
        return cls(**{name: row[name] for name in cls.model_fields})


class NumberGapsOut(Dto):
    """شماره‌های بی‌حساب یک دوره. شمارهٔ درون رزرو فعال کسری نیست و جدا می‌آید."""

    series_id: UUID
    period_key: str
    next_value: int
    missing_count: int
    gaps: list[NumberGapOut]
    more: bool = Field(description="More gaps exist than are listed.")
    active_reservations: list[ReservationOut]


class ReservationIn(Dto):
    device_id: UUID
    date: BusinessDate
    size: Annotated[StrictInt, Field(ge=1, le=MAX_RANGE)]


class ReservationCloseIn(Dto):
    reason: Reason


class ReservationCloseOut(Dto):
    reservation: ReservationOut
    voided_count: int


class SeriesVoidIn(Dto):
    period_key: PeriodKey
    first: PositiveInt
    last: PositiveInt | None = Field(default=None, description="Last number of the range; empty for one number.")
    reason: Reason


class SeriesVoidOut(Dto):
    series_id: UUID
    period_key: str
    first: int
    last: int
    voided_count: int


# ---------------------------------------------------------------- کار مدیر سری‌ها


class SeriesService:
    def __init__(self) -> None:
        self._numbers = NumberingRepository()
        self._numbering = NumberingService()

    async def list_series(self, uow: UnitOfWork) -> Select[Any]:
        return await _SERIES.apply(uow, self._numbers.listing())

    async def get(self, uow: UnitOfWork, series_id: UUID) -> SeriesOut:
        return SeriesOut.from_row(await self._numbers.row(uow, (await self._visible(uow, series_id)).id))

    async def create(self, uow: UnitOfWork, body: SeriesIn) -> SeriesOut:
        await current_authorizer().require(uow, MANAGE, ScopeRef(company_id=body.company_id, branch_id=body.branch_id))
        _check_place(body)
        values = await self._numbering.series_values(uow, SeriesSpec(**dict(body)))
        if body.is_default:
            await self._demote(uow, values)
        series_id = await self._numbers.insert(uow, values)
        _created(uow, series_id, values)
        return SeriesOut.from_row(await self._numbers.row(uow, series_id))

    async def update(self, uow: UnitOfWork, series_id: UUID, body: SeriesPatch, expected_version: int) -> SeriesOut:
        series = await self._managed(uow, series_id, MANAGE)
        if series.row_version != expected_version:
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        wanted = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
        changes = {name: value for name, value in wanted.items() if value != getattr(series, name)}
        if not changes:
            return SeriesOut.from_row(await self._numbers.row(uow, series_id))
        after = replace(series, **changes)
        if {"pattern", "prefix"} & changes.keys():
            if series.allocation is not Allocation.SERVER:
                # دستگاه این الگو را با خود دارد و آفلاین چاپ می‌کند؛ عوض شدنش رسیدهای همگام‌نشده را رد می‌کرد
                raise ProblemError(ErrorCode.NUMBERING_SERIES_IN_USE)
            if pattern_problem(after.pattern, after.scope, after.codes):
                raise _refused("/pattern", ErrorCode.NUMBERING_PATTERN_INVALID)
            await self._check_repeats(uow, after, "/pattern" if "pattern" in changes else "/prefix")
        if after.is_default and after.is_active and {"is_default", "is_active"} & changes.keys():
            await self._demote(uow, asdict(after))
        row = await self._numbers.update(uow, series_id, changes, expected_version)
        diff = {name: [getattr(series, name), value] for name, value in changes.items()}
        _audit(uow, "core.number_series.update", series, {"changes": diff})
        return SeriesOut.from_row(row)

    async def preview(self, uow: UnitOfWork, series_id: UUID, doc_date: date) -> SeriesPreviewOut:
        series = await self._visible(uow, series_id)
        key, value, formatted = await self._numbering.next_number(uow, series, doc_date)
        return SeriesPreviewOut(period_key=key, value=value, formatted=formatted)

    async def gaps(self, uow: UnitOfWork, series_id: UUID, period: str) -> NumberGapsOut:
        series = await self._visible(uow, series_id)
        if not period_matches(series.reset_policy, period):
            raise _refused("/query/period", ErrorCode.VALIDATION_INVALID)
        ranges = await self._numbers.gap_ranges(uow, series_id, period)
        reservations = await self._numbers.active_reservations(uow, series_id, period)
        return NumberGapsOut(
            series_id=series_id,
            period_key=period,
            next_value=await self._numbers.next_value(uow, series, period),
            missing_count=sum(r.gap_end - r.gap_start + 1 for r in ranges),
            gaps=[NumberGapOut(first=r.gap_start, last=r.gap_end) for r in ranges[:MAX_GAPS]],
            more=len(ranges) > MAX_GAPS,
            active_reservations=[ReservationOut.from_row(r) for r in reservations[:MAX_GAPS]],
        )

    async def reserve(self, uow: UnitOfWork, series_id: UUID, body: ReservationIn) -> ReservationOut:
        series = await self._managed(uow, series_id, RESERVE)
        key, _, _ = await self._numbering.next_number(uow, series, body.date)
        reservation = await self._numbering.reserve_range(
            uow, series_id=series_id, device_id=body.device_id, period_key=key, size=body.size
        )
        return ReservationOut.from_row(asdict(reservation))

    async def close_reservation(
        self, uow: UnitOfWork, reservation_id: UUID, body: ReservationCloseIn
    ) -> ReservationCloseOut:
        reservation = await self._numbers.reservation(uow, reservation_id)
        if reservation is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        await self._managed(uow, reservation["series_id"], RESERVE)
        voided = await self._numbering.close_reservation(uow, reservation_id, body.reason)
        closed = await self._numbers.reservation(uow, reservation_id)
        if closed is None:
            raise ProblemError(ErrorCode.INTERNAL_INVARIANT)
        return ReservationCloseOut(reservation=ReservationOut.from_row(closed), voided_count=voided)

    async def void(self, uow: UnitOfWork, series_id: UUID, body: SeriesVoidIn) -> SeriesVoidOut:
        await self._managed(uow, series_id, VOID)
        last = body.first if body.last is None else body.last
        if last < body.first:
            raise _refused("/last", ErrorCode.VALIDATION_INVALID)
        count = await self._numbering.void_range(
            uow, series_id=series_id, period_key=body.period_key, first=body.first, last=last, reason=body.reason
        )
        return SeriesVoidOut(
            series_id=series_id, period_key=body.period_key, first=body.first, last=last, voided_count=count
        )

    # ------------------------------------------------------------ درونی

    async def _visible(self, uow: UnitOfWork, series_id: UUID) -> SeriesRow:
        series = await self._numbers.get(uow, series_id)
        if series is None or not await self._sees(uow, series):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return series

    async def _managed(self, uow: UnitOfWork, series_id: UUID, permission: str) -> SeriesRow:
        """سری‌ای که این کاربر رویش این فرمان را دارد.

        مجوز فرمان بس است و مجوز خواندن نمی‌خواهد (مثل صندوقی که فقط بازه می‌گیرد). بی آن، سری‌ای که کاربر می‌بیند ۴۰۳ و
        سری‌ای که نمی‌بیند ۴۰۴ است، تا پاسخ نگوید چنین سری‌ای هست.
        """
        series = await self._numbers.get(uow, series_id)
        if series is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        try:
            await current_authorizer().require(uow, permission, _place(series))
        except ProblemError as exc:
            if exc.code is ErrorCode.AUTH_FORBIDDEN and not await self._sees(uow, series):
                raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND) from None
            raise
        return series

    @staticmethod
    async def _sees(uow: UnitOfWork, series: SeriesRow) -> bool:
        return await current_authorizer().holds(uow, READ, _place(series))

    async def _check_repeats(self, uow: UnitOfWork, after: SeriesRow, pointer: str) -> None:
        """الگوی تازه نباید در ادامهٔ همان دوره متنی را بسازد که پیش‌تر صادر شده است.

        `A-1{seq}` پس از «A-11» به `A-{seq}` برود، شمارهٔ ۱۱ دوباره «A-11» می‌شود؛ یکتایی دفتر شماره آن را رد می‌کرد و هیچ
        سند دیگری در آن دوره ثبت نمی‌شد.
        """
        repeated = await self._numbers.reissued(uow, after.id, issued_text_regex(after.pattern, after.codes))
        if repeated is not None:
            code = ErrorCode.NUMBERING_PATTERN_REPEATS
            errors = [FieldError(pointer=pointer, code=code)]
            raise ProblemError(code, params={"formatted": repeated}, errors=errors)

    async def _demote(self, uow: UnitOfWork, values: Mapping[str, Any]) -> None:
        """پیش‌فرض کنونی همین جای خالی را در همان تراکنش برمی‌دارد تا هیچ لحظه‌ای بی پیش‌فرض نماند."""
        for series in await self._numbers.demote_default(uow, values):
            _audit(uow, "core.number_series.update", series, {"changes": {"is_default": [True, False]}})


def _place(series: SeriesRow) -> ScopeRef:
    return ScopeRef(company_id=series.company_id, branch_id=series.branch_id)


def _is_same_series(existing: SeriesRow, spec: SeriesSpec) -> bool:
    of_branch = spec.scope is not SeriesScope.BRANCH or existing.branch_id == spec.branch_id
    return of_branch and all(getattr(existing, name) == getattr(spec, name) for name in _IDENTITY)


def _check_size(size: int) -> None:
    if not 1 <= size <= MAX_RANGE:
        raise ProblemError(ErrorCode.NUMBERING_OUT_OF_RANGE)


def _created(uow: UnitOfWork, series_id: UUID, values: Mapping[str, Any]) -> None:
    shown = ("code", "doc_type", "pattern", "reset_policy", "allocation", "start_value", "is_default")
    uow.record_audit(
        AuditEntry(
            action="core.number_series.create",
            resource_type="core.number_series",
            resource_id=series_id,
            company_id=values["company_id"],
            branch_id=values["branch_id"],
            details={name: values[name] for name in shown},
        )
    )


def _audit(
    uow: UnitOfWork, action: str, series: SeriesRow, details: Mapping[str, Any], reason: str | None = None
) -> None:
    uow.record_audit(
        AuditEntry(
            action=action,
            resource_type="core.number_series",
            resource_id=series.id,
            company_id=series.company_id,
            branch_id=series.branch_id,
            reason=None if reason is None else _reason(reason),
            details={"code": series.code, **details},
        )
    )


def _check_place(body: SeriesIn) -> None:
    """جای سری با دامنه‌اش می‌خواند؛ همان CHECKهای جدول با نشانی فیلد."""
    if (body.scope is SeriesScope.DEVICE) != (body.device_id is not None):
        raise _refused("/device_id", ErrorCode.VALIDATION_INVALID)
    if body.scope is SeriesScope.BRANCH and body.branch_id is None:
        raise _refused("/branch_id", ErrorCode.VALIDATION_INVALID)
    if body.scope is SeriesScope.COMPANY and body.branch_id is not None:
        raise _refused("/branch_id", ErrorCode.VALIDATION_INVALID)
    if (body.scope is SeriesScope.DEVICE) != (body.allocation is Allocation.DEVICE):
        raise _refused("/allocation", ErrorCode.VALIDATION_INVALID)


def _checked_pattern(spec: SeriesSpec, codes: Codes) -> str:
    """الگوی ذخیره‌شدنی. سری‌ای که دستگاه آفلاین چاپش می‌کند کدهای ثابت را درون خود الگو دارد، نه به شکل توکن."""
    pattern = spec.pattern
    if spec.allocation is not Allocation.SERVER:
        if spec.device_code is not None and not _DEVICE_CODE_RE.fullmatch(spec.device_code):
            raise ValueError(f"invalid device code {spec.device_code!r}")
        pattern = bake_pattern(pattern, codes, spec.device_code if spec.scope is SeriesScope.DEVICE else None)
    if pattern_problem(pattern, spec.scope, codes):
        raise _refused("/pattern", ErrorCode.NUMBERING_PATTERN_INVALID)
    return pattern


def _reason(value: str) -> str:
    return fa_normalize_text(value)


def _refused(pointer: str, code: ErrorCode) -> ProblemError:
    return ProblemError(ErrorCode.VALIDATION_FAILED, errors=[FieldError(pointer=pointer, code=code)])
