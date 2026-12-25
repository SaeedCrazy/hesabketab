"""دسترسی به دورهٔ نگهداری، توقیف قانونی و درخواست دادهٔ شخصی (۰۲ §۵.۱۶)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Integer, Select, Uuid, and_, func, insert, or_, select, text, update

from hesabketab.core.domain.retention import HoldScope, RequestedVia, RequestStatus, RequestType, SubjectType
from hesabketab.core.infra.tables_retention import DATA_REQUEST, LEGAL_HOLD, RETENTION_CLASS, RETENTION_OVERRIDE
from hesabketab.kernel.db.fn import DbFn, call_one
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = [
    "DataRequestRepository",
    "DataRequestRow",
    "HoldRepository",
    "HoldRow",
    "PeriodRow",
    "RetentionRepository",
]

_C, _O, _H, _R = RETENTION_CLASS.c, RETENTION_OVERRIDE.c, LEGAL_HOLD.c, DATA_REQUEST.c

PURGE_ON_HOLD = DbFn("core.purge_on_hold", {"p_tenant": Uuid()}, returns=bool)

_KEY = "hashtextextended('core.legal_hold:' || CAST(:tenant AS text), 0)"
_HOLD_LOCK = text(f"SELECT pg_advisory_xact_lock({_KEY})")
_PURGE_LOCK = text(f"SELECT pg_advisory_xact_lock_shared({_KEY})")


def _days(period: ColumnElement[Any]) -> ColumnElement[int]:
    return func.date_part("day", period).cast(Integer)  # دوره فقط روز است (CHECK جدول)


@dataclass(frozen=True, slots=True)
class PeriodRow:
    """یک کلاس نگهداری با دورهٔ همین کسب‌وکار."""

    code: str
    basis: str
    action: str
    legal: bool  # دوره‌اش از قانون می‌آید
    default_days: int | None
    min_days: int | None
    max_days: int | None
    override_days: int | None
    row_version: int | None
    set_by: UUID | None
    set_at: datetime | None


class RetentionRepository:
    def _periods(self, uow: UnitOfWork) -> Select[Any]:
        joined = RETENTION_CLASS.outerjoin(
            RETENTION_OVERRIDE, and_(_O.tenant_id == uow.tenant_id, _O.class_code == _C.code)
        )
        return select(
            _C.code,
            _C.basis,
            _C.action,
            _C.rules_param_key.is_not(None).label("legal"),
            _days(_C.default_period).label("default_days"),
            _days(_C.min_period).label("min_days"),
            _days(_C.max_period).label("max_days"),
            _days(_O.period).label("override_days"),
            _O.row_version,
            _O.set_by,
            _O.set_at,
        ).select_from(joined)

    async def periods(self, uow: UnitOfWork) -> list[PeriodRow]:
        return [PeriodRow(*row) for row in await uow.session.execute(self._periods(uow).order_by(_C.code))]

    async def period(self, uow: UnitOfWork, code: str) -> PeriodRow | None:
        row = (await uow.session.execute(self._periods(uow).where(_C.code == code))).one_or_none()
        return None if row is None else PeriodRow(*row)

    async def put(
        self, uow: UnitOfWork, code: str, *, days: int, by: UUID, expected_version: int | None
    ) -> PeriodRow | None:
        """None: نسخه‌ای که فراخوان دیده دیگر آخرین نیست، یا «هنوز مقداری نیست» دیگر درست نیست."""
        period = timedelta(days=days)
        if expected_version is None:
            taken = select(_O.id).where(_O.tenant_id == uow.tenant_id, _O.class_code == code)
            if await uow.session.scalar(taken) is not None:
                return None
            row = {"tenant_id": uow.tenant_id, "class_code": code, "period": period, "set_by": by}
            await uow.session.execute(insert(RETENTION_OVERRIDE).values(row))
            return await self.period(uow, code)
        stmt = (
            update(RETENTION_OVERRIDE)
            .where(_O.tenant_id == uow.tenant_id, _O.class_code == code, _O.row_version == expected_version)
            .values(period=period, set_by=by, set_at=func.now())
            .returning(_O.id)
        )
        if await uow.session.scalar(stmt) is None:
            return None
        return await self.period(uow, code)

    async def legal(self, uow: UnitOfWork, code: str) -> bool:
        found: bool | None = await uow.session.scalar(select(_C.rules_param_key.is_not(None)).where(_C.code == code))
        if found is None:
            raise LookupError(f"unknown retention class {code}")
        return found

    async def cutoff(self, uow: UnitOfWork, code: str) -> datetime:
        """ردیف کهنه‌تر از این لحظه مهلتش گذشته است؛ دورهٔ همین کسب‌وکار، با سقف و کف کلاس."""
        period = func.core.retention_period(uow.tenant_id, code)
        found: datetime = await uow.session.scalar(select(func.now() - period))  # type: ignore[assignment]
        return found


class HoldRepository:
    async def lock_for_change(self, uow: UnitOfWork) -> None:
        """ثبت توقیف پشت پاک‌سازیِ در جریان می‌ایستد؛ پاک‌سازی بعدی آن را می‌بیند."""
        await uow.session.execute(_HOLD_LOCK, {"tenant": uow.tenant_id})

    async def lock_for_purge(self, uow: UnitOfWork) -> bool:
        """قفل اشتراکی و سپس وضعیت: True یعنی کل کسب‌وکار یا شرکتی از آن زیر توقیف است و هیچ چیزی پاک نمی‌شود."""
        await uow.session.execute(_PURGE_LOCK, {"tenant": uow.tenant_id})
        return await call_one(uow, PURGE_ON_HOLD, p_tenant=uow.tenant_id)

    async def on_subject(self, uow: UnitOfWork, subject_type: str, subject_id: UUID) -> bool:
        """توقیفی که دادهٔ این شخص را نگه می‌دارد: کسب‌وکار، شرکت یا خود شخص."""
        stmt = select(_H.id).where(
            _H.tenant_id == uow.tenant_id,
            _H.released_at.is_(None),
            or_(
                _H.scope.in_(("tenant", "company")),
                and_(_H.scope == "subject", _H.subject_type == subject_type, _H.subject_id == subject_id),
            ),
        )
        return await uow.session.scalar(stmt.limit(1)) is not None

    def listing(self, uow: UnitOfWork) -> Select[Any]:
        return select(*_HOLD).where(_H.tenant_id == uow.tenant_id)

    async def add(self, uow: UnitOfWork, values: Mapping[str, Any]) -> HoldRow:
        stmt = insert(LEGAL_HOLD).values(tenant_id=uow.tenant_id, **values).returning(*_HOLD)
        return HoldRow(*(await uow.session.execute(stmt)).one())

    async def get(self, uow: UnitOfWork, hold_id: UUID, *, lock: bool = False) -> HoldRow | None:
        stmt = select(*_HOLD).where(_H.tenant_id == uow.tenant_id, _H.id == hold_id)
        row = (await uow.session.execute(stmt.with_for_update() if lock else stmt)).one_or_none()
        return None if row is None else HoldRow(*row)

    async def release(self, uow: UnitOfWork, hold_id: UUID, by: UUID) -> HoldRow:
        stmt = (
            update(LEGAL_HOLD)
            .where(_H.tenant_id == uow.tenant_id, _H.id == hold_id)
            .values(released_at=func.now(), released_by=by)
            .returning(*_HOLD)
        )
        return HoldRow(*(await uow.session.execute(stmt)).one())


@dataclass(frozen=True, slots=True)
class HoldRow:
    id: UUID
    scope: HoldScope
    company_id: UUID | None
    resource_type: str | None
    resource_id: UUID | None
    subject_type: SubjectType | None
    subject_id: UUID | None
    reason: str = field(repr=False)
    placed_by: UUID | None
    placed_by_staff_id: UUID | None
    placed_at: datetime
    released_at: datetime | None
    released_by: UUID | None


@dataclass(frozen=True, slots=True)
class DataRequestRow:
    id: UUID
    subject_type: SubjectType
    subject_id: UUID
    request_type: RequestType
    status: RequestStatus
    requested_via: RequestedVia
    requested_by: UUID
    approved_by: UUID | None
    decision_note: str | None = field(repr=False)
    plan: list[dict[str, Any]]
    result: dict[str, Any] | None
    received_at: datetime
    decided_at: datetime | None
    completed_at: datetime | None
    row_version: int


_HOLD = tuple(_H[f.name] for f in fields(HoldRow))
_REQUEST = tuple(_R[f.name] for f in fields(DataRequestRow))


class DataRequestRepository:
    def listing(self, uow: UnitOfWork) -> Select[Any]:
        return select(*_REQUEST).where(_R.tenant_id == uow.tenant_id)

    async def add(self, uow: UnitOfWork, values: Mapping[str, Any]) -> DataRequestRow:
        stmt = insert(DATA_REQUEST).values(tenant_id=uow.tenant_id, **values).returning(*_REQUEST)
        return DataRequestRow(*(await uow.session.execute(stmt)).one())

    async def get(self, uow: UnitOfWork, request_id: UUID, *, lock: bool = False) -> DataRequestRow | None:
        stmt = select(*_REQUEST).where(_R.tenant_id == uow.tenant_id, _R.id == request_id)
        row = (await uow.session.execute(stmt.with_for_update() if lock else stmt)).one_or_none()
        return None if row is None else DataRequestRow(*row)

    async def set(self, uow: UnitOfWork, request_id: UUID, values: Mapping[str, Any]) -> DataRequestRow:
        stmt = (
            update(DATA_REQUEST)
            .where(_R.tenant_id == uow.tenant_id, _R.id == request_id)
            .values(**values)
            .returning(*_REQUEST)
        )
        return DataRequestRow(*(await uow.session.execute(stmt)).one())
