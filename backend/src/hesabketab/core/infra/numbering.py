"""دسترسی به دادهٔ شماره‌گذاری: سری‌ها، شمارنده، رزروها و توابع `core.number_*`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Integer,
    Numeric,
    RowMapping,
    Select,
    Text,
    TextClause,
    Uuid,
    and_,
    bindparam,
    cast,
    func,
    literal,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.types import TypeEngine

from hesabketab.core.domain.numbering import Allocation, Codes, ResetPolicy, SeriesScope
from hesabketab.core.infra.tables_numbering import (
    BRANCH_CODE,
    COMPANY_CODE,
    DEVICE_PLACE,
    NUMBER_COUNTER,
    NUMBER_ISSUED,
    NUMBER_RESERVATION,
    NUMBER_SERIES,
)
from hesabketab.kernel.db.fn import DbFn, call_many, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.errors import ErrorCode

__all__ = [
    "GapRow",
    "IssuedRow",
    "NumberedWrite",
    "NumberingRepository",
    "ReservationRow",
    "SeriesRow",
]


@dataclass(frozen=True, slots=True)
class SeriesRow:
    """یک سری با کدهای شرکت و شعبه‌اش."""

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
    row_version: int
    company_code: str
    branch_code: str | None

    @property
    def codes(self) -> Codes:
        return Codes(self.prefix, self.company_code, self.branch_code)


@dataclass(frozen=True, slots=True)
class IssuedRow:
    number_id: UUID
    value: int
    formatted: str


@dataclass(frozen=True, slots=True)
class ReservationRow:
    tenant_id: UUID
    id: UUID
    series_id: UUID
    period_key: str
    device_id: UUID
    range_start: int
    range_end: int
    status: str
    reserved_by: UUID | None
    reserved_at: datetime
    closed_at: datetime | None
    close_reason: str | None


@dataclass(frozen=True, slots=True)
class GapRow:
    gap_start: int
    gap_end: int


_SERIES_PERIOD: dict[str, TypeEngine[Any]] = {"p_series_id": Uuid(), "p_period_key": Text()}

NUMBER_NEXT = DbFn(
    "core.number_next",
    _SERIES_PERIOD | {"p_template": Text(), "p_doc_type": Text(), "p_doc_id": Uuid()},
    returns=IssuedRow,
)
NUMBER_RESERVE_RANGE = DbFn(
    "core.number_reserve_range",
    _SERIES_PERIOD | {"p_device_id": Uuid(), "p_size": Integer()},
    returns=ReservationRow,
)
NUMBER_RECORD_EXTERNAL = DbFn(
    "core.number_record_external",
    _SERIES_PERIOD
    | {
        "p_value": BigInteger(),
        "p_formatted": Text(),
        "p_doc_type": Text(),
        "p_doc_id": Uuid(),
        "p_device_id": Uuid(),
        "p_reservation_id": Uuid(),
    },
    returns=UUID,
)
NUMBER_VOID = DbFn("core.number_void", _SERIES_PERIOD | {"p_value": BigInteger(), "p_reason": Text()}, returns=UUID)
NUMBER_VOID_RANGE = DbFn(
    "core.number_void_range",
    _SERIES_PERIOD | {"p_from": BigInteger(), "p_to": BigInteger(), "p_reason": Text()},
    returns=int,
)
NUMBER_CLOSE_RESERVATION = DbFn(
    "core.number_close_reservation", {"p_reservation_id": Uuid(), "p_reason": Text()}, returns=int
)
NUMBER_GAPS = DbFn("core.number_gaps", _SERIES_PERIOD, returns=int, many=True)
NUMBER_GAP_RANGES = DbFn("core.number_gap_ranges", _SERIES_PERIOD, returns=GapRow, many=True)

# پارامترهایی از تابع سند که از شمارهٔ همان لحظه پر می‌شوند ← ستون `core.number_next`
_ISSUED = {"p_reference_no": "value", "p_reference_text": "formatted", "p_number_issued_id": "number_id"}


@dataclass(frozen=True, slots=True)
class NumberedWrite:
    """تابع SQL ماژول که سند شماره‌دار را می‌نویسد، با همهٔ مقدارهایش جز خود شماره.

    تابع باید `p_reference_no`، `p_reference_text` و `p_number_issued_id` داشته باشد.
    """

    fn: DbFn[Any]
    params: Mapping[str, object]

    def __post_init__(self) -> None:
        if set(self.params) | set(_ISSUED) != set(self.fn.params) or set(self.params) & set(_ISSUED):
            raise TypeError(f"{self.fn.name} takes the number and exactly {sorted(set(self.fn.params) - set(_ISSUED))}")

    @property
    def statement(self) -> TextClause:
        """شماره و سند در یک دستور؛ نام تابع و پارامترها را `DbFn` سنجیده است و مقدارها bind هستند."""
        issued = ", ".join(f"{p} => n.{column}" for p, column in _ISSUED.items())
        given = "".join(f", {p} => :{p}" for p in self.params)
        number = ", ".join(f"{p} => :n_{p}" for p in NUMBER_NEXT.params)
        sql = (
            f"SELECT n.number_id, n.value, n.formatted, {self.fn.name}({issued}{given})"  # noqa: S608
            f" FROM {NUMBER_NEXT.name}({number}) AS n"
        )
        own = [bindparam(p, type_=self.fn.params[p]) for p in self.params]
        return text(sql).bindparams(*own, *(bindparam(f"n_{p}", type_=t) for p, t in NUMBER_NEXT.params.items()))


SEQ_PADDING = r"\{seq:[0-9]+\}"
_S = NUMBER_SERIES.c
_WITH_CODES = NUMBER_SERIES.join(COMPANY_CODE, COMPANY_CODE.c.id == _S.company_id).outerjoin(
    BRANCH_CODE, BRANCH_CODE.c.id == _S.branch_id
)
_OWN_COLUMNS = tuple(_S[f.name] for f in fields(SeriesRow) if f.name not in {"company_code", "branch_code"})


def _series(row: RowMapping) -> SeriesRow:
    values = dict(row)
    return SeriesRow(
        **values
        | {
            "scope": SeriesScope(values["scope"]),
            "allocation": Allocation(values["allocation"]),
            "reset_policy": ResetPolicy(values["reset_policy"]),
        }
    )


def _select() -> Select[Any]:
    return select(
        *_OWN_COLUMNS, COMPANY_CODE.c.code.label("company_code"), BRANCH_CODE.c.code.label("branch_code")
    ).select_from(_WITH_CODES)


class NumberingRepository:
    def listing(self) -> Select[Any]:
        """همهٔ سری‌های مستأجر؛ دامنه را سرویس می‌گذارد (`ScopedQuery`)."""
        return select(NUMBER_SERIES)

    async def get(self, uow: UnitOfWork, series_id: UUID) -> SeriesRow | None:
        row = (await uow.session.execute(_select().where(_S.id == series_id))).mappings().one_or_none()
        return None if row is None else _series(row)

    async def row(self, uow: UnitOfWork, series_id: UUID) -> RowMapping:
        return (await uow.session.execute(select(NUMBER_SERIES).where(_S.id == series_id))).mappings().one()

    async def by_code(self, uow: UnitOfWork, company_id: UUID, code: str) -> SeriesRow | None:
        stmt = _select().where(_S.company_id == company_id, _S.code == code)
        row = (await uow.session.execute(stmt)).mappings().one_or_none()
        return None if row is None else _series(row)

    async def default_for(
        self, uow: UnitOfWork, *, company_id: UUID, doc_type: str, branch_id: UUID | None, device_id: UUID | None
    ) -> SeriesRow | None:
        """مشخص‌ترین سری پیش‌فرض فعال: دستگاه، سپس شعبه، سپس شرکت."""
        # مقایسه با None در SQLAlchemy «IS NULL» می‌شود و سند بی دستگاه، سری هر شعبه‌ای را می‌گرفت
        of_branch = (
            _S.branch_id.is_(None) if branch_id is None else or_(_S.branch_id.is_(None), _S.branch_id == branch_id)
        )
        place = and_(_S.device_id.is_(None), of_branch)
        stmt = (
            _select()
            .where(
                _S.company_id == company_id,
                _S.doc_type == doc_type,
                _S.is_active,
                _S.is_default,
                place if device_id is None else or_(_S.device_id == device_id, place),
            )
            .order_by(_S.device_id.is_(None), _S.branch_id.is_(None))
            .limit(1)
        )
        row = (await uow.session.execute(stmt)).mappings().one_or_none()
        return None if row is None else _series(row)

    async def insert(self, uow: UnitOfWork, values: Mapping[str, Any]) -> UUID:
        stmt = insert(NUMBER_SERIES).values(tenant_id=uow.tenant_id, **values).returning(_S.id)
        created: UUID = (await uow.session.execute(stmt)).scalar_one()
        return created

    async def insert_missing(self, uow: UnitOfWork, values: Mapping[str, Any]) -> UUID | None:
        """درج اگر هیچ قید یکتایی مانع نشود (کد، پیش‌فرض یا الگوی دستگاه)."""
        stmt = insert(NUMBER_SERIES).values(tenant_id=uow.tenant_id, **values).on_conflict_do_nothing().returning(_S.id)
        created: UUID | None = await uow.session.scalar(stmt)
        return created

    async def update(
        self, uow: UnitOfWork, series_id: UUID, values: Mapping[str, Any], expected_version: int
    ) -> RowMapping:
        return await update_versioned(
            uow,
            NUMBER_SERIES,
            id=series_id,
            expected_version=expected_version,
            values=values,
            not_found=ErrorCode.RESOURCE_NOT_FOUND,
        )

    async def demote_default(self, uow: UnitOfWork, values: Mapping[str, Any]) -> list[SeriesRow]:
        """پیش‌فرض فعال همین شرکت، سند، شعبه و دستگاه دیگر پیش‌فرض نیست."""
        same_place = [_S[name].is_not_distinct_from(values[name]) for name in ("branch_id", "device_id")]
        stmt = (
            update(NUMBER_SERIES)
            .where(
                _S.company_id == values["company_id"],
                _S.doc_type == values["doc_type"],
                *same_place,
                _S.is_default,
                _S.is_active,
            )
            .values(is_default=False)
            .returning(_S.id)
        )
        if "id" in values:
            stmt = stmt.where(_S.id != values["id"])
        demoted = list((await uow.session.execute(stmt)).scalars())
        return [series for i in demoted if (series := await self.get(uow, i)) is not None]

    async def device_pattern_owner(self, uow: UnitOfWork, company_id: UUID, doc_type: str, pattern: str) -> str | None:
        """کد سری دستگاهی که جز شمار صفرهای `{seq:N}` همین الگو را دارد. قفل، ساخت هم‌زمان دو صندوق را پشت هم می‌گذارد."""
        await uow.session.execute(
            select(func.pg_advisory_xact_lock(func.hashtextextended(f"core.number_series:{company_id}:{doc_type}", 0)))
        )
        bare = func.regexp_replace(_S.pattern, SEQ_PADDING, "{seq}")
        stmt = select(_S.code).where(
            _S.company_id == company_id,
            _S.doc_type == doc_type,
            _S.scope == SeriesScope.DEVICE,
            bare == func.regexp_replace(literal(pattern), SEQ_PADDING, "{seq}"),
        )
        code: str | None = await uow.session.scalar(stmt.limit(1))
        return code

    async def codes(self, uow: UnitOfWork, company_id: UUID, branch_id: UUID | None) -> tuple[str, str | None] | None:
        """کد شرکت و شعبهٔ همان شرکت؛ None یعنی یکی از آن‌ها در این مستأجر نیست."""
        on_branch = and_(BRANCH_CODE.c.company_id == COMPANY_CODE.c.id, BRANCH_CODE.c.id == branch_id)
        stmt = (
            select(COMPANY_CODE.c.code, BRANCH_CODE.c.id, BRANCH_CODE.c.code)
            .select_from(COMPANY_CODE.outerjoin(BRANCH_CODE, on_branch))
            .where(COMPANY_CODE.c.id == company_id)
        )
        row = (await uow.session.execute(stmt)).one_or_none()
        if row is None or (branch_id is not None and row[1] is None):
            return None
        return row[0], row[2]

    async def device_place(self, uow: UnitOfWork, device_id: UUID) -> tuple[UUID, UUID | None] | None:
        """شرکت و شعبهٔ دستگاه؛ None یعنی در این مستأجر نیست."""
        columns = DEVICE_PLACE.c
        row = (
            await uow.session.execute(select(columns.company_id, columns.branch_id).where(columns.id == device_id))
        ).one_or_none()
        return None if row is None else (row[0], row[1])

    async def next_value(self, uow: UnitOfWork, series: SeriesRow, period_key: str) -> int:
        """عدد بعدی شمارنده، بی تخصیص؛ دوره‌ای که هنوز شماره نداده از مقدار شروع است."""
        columns = NUMBER_COUNTER.c
        stmt = select(columns.next_value).where(columns.series_id == series.id, columns.period_key == period_key)
        value: int | None = await uow.session.scalar(stmt)
        return series.start_value if value is None else value

    async def reissued(self, uow: UnitOfWork, series_id: UUID, regex: str) -> str | None:
        """شماره‌ای صادرشده که این الگو (`issued_text_regex`) در ادامهٔ همان دوره دوباره می‌ساخت، یا None."""
        counter, issued = NUMBER_COUNTER.c, NUMBER_ISSUED.c
        same_period = and_(issued.series_id == counter.series_id, issued.period_key == counter.period_key)
        stmt = (
            select(issued.formatted)
            .select_from(NUMBER_COUNTER.join(NUMBER_ISSUED, same_period))
            .where(
                counter.series_id == series_id,
                issued.status == "used",
                # شرط عدد فقط روی متنی حساب می‌شود که جور شده است؛ برای بقیه NULL است
                cast(func.substring(issued.formatted, regex), Numeric) >= counter.next_value,
            )
            .limit(1)
        )
        formatted: str | None = await uow.session.scalar(stmt)
        return formatted

    async def reservation(self, uow: UnitOfWork, reservation_id: UUID) -> RowMapping | None:
        stmt = select(NUMBER_RESERVATION).where(NUMBER_RESERVATION.c.id == reservation_id)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def active_reservations(self, uow: UnitOfWork, series_id: UUID, period_key: str) -> list[RowMapping]:
        columns = NUMBER_RESERVATION.c
        stmt = (
            select(NUMBER_RESERVATION)
            .where(columns.series_id == series_id, columns.period_key == period_key, columns.status == "active")
            .order_by(columns.range_start)
        )
        return list((await uow.session.execute(stmt)).mappings())

    # ------------------------------------------------------------ توابع core.number_*

    async def next(
        self,
        uow: UnitOfWork,
        series_id: UUID,
        period_key: str,
        template: str,
        doc_type: str,
        doc_id: UUID,
        write: NumberedWrite | None = None,
    ) -> IssuedRow:
        """شمارهٔ بعدی و، اگر `write` داده شود، خود سند با همان شماره در همان دستور."""
        number = {
            "p_series_id": series_id,
            "p_period_key": period_key,
            "p_template": template,
            "p_doc_type": doc_type,
            "p_doc_id": doc_id,
        }
        if write is None:
            return await call_one(uow, NUMBER_NEXT, **number)
        values = {f"n_{p}": value for p, value in number.items()} | dict(write.params)
        row = (await uow.session.execute(write.statement, values)).one()
        return IssuedRow(row.number_id, row.value, row.formatted)

    async def reserve(
        self, uow: UnitOfWork, series_id: UUID, period_key: str, device_id: UUID, size: int
    ) -> ReservationRow:
        return await call_one(
            uow,
            NUMBER_RESERVE_RANGE,
            p_series_id=series_id,
            p_period_key=period_key,
            p_device_id=device_id,
            p_size=size,
        )

    async def record_external(self, uow: UnitOfWork, **values: object) -> UUID:
        return await call_one(uow, NUMBER_RECORD_EXTERNAL, **{f"p_{name}": value for name, value in values.items()})

    async def void(self, uow: UnitOfWork, series_id: UUID, period_key: str, value: int, reason: str) -> UUID:
        return await call_one(
            uow, NUMBER_VOID, p_series_id=series_id, p_period_key=period_key, p_value=value, p_reason=reason
        )

    async def void_range(
        self, uow: UnitOfWork, series_id: UUID, period_key: str, first: int, last: int, reason: str
    ) -> int:
        return await call_one(
            uow,
            NUMBER_VOID_RANGE,
            p_series_id=series_id,
            p_period_key=period_key,
            p_from=first,
            p_to=last,
            p_reason=reason,
        )

    async def close_reservation(self, uow: UnitOfWork, reservation_id: UUID, reason: str) -> int:
        return await call_one(uow, NUMBER_CLOSE_RESERVATION, p_reservation_id=reservation_id, p_reason=reason)

    async def gaps(self, uow: UnitOfWork, series_id: UUID, period_key: str) -> list[int]:
        return await call_many(uow, NUMBER_GAPS, p_series_id=series_id, p_period_key=period_key)

    async def gap_ranges(self, uow: UnitOfWork, series_id: UUID, period_key: str) -> list[GapRow]:
        return await call_many(uow, NUMBER_GAP_RANGES, p_series_id=series_id, p_period_key=period_key)
