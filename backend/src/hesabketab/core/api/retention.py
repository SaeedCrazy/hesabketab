"""دورهٔ نگهداری، توقیف قانونی و درخواست دادهٔ شخصی (۰۲ §۵.۱۶؛ INV-RET-01..05، ADR 0018).

هر سه مجوزی حساس می‌خواهند. توقیف قانونی از دو قلاب جلوتر است: تا آزاد نشده نه پاک‌سازی دوره‌ای کاری می‌کند و نه حذف به
درخواست شخص. متن هیچ درخواستی در لاگ یا رویداد نمی‌آید.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from typing import Annotated, Any, Final, Literal, Self
from uuid import UUID

import structlog
from pydantic import AfterValidator, AwareDatetime, Field, JsonValue, StrictInt, model_validator
from sqlalchemy import Select

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.events.core import DataRequestCompleted
from hesabketab.core.api.authz import critical_actor
from hesabketab.core.api.retention_hooks import (
    DataLocation,
    DataSubject,
    ErasureHook,
    ErasureResult,
    RetentionHook,
)
from hesabketab.core.domain.retention import (
    SHARED_PURGE,
    HoldScope,
    RequestedVia,
    RequestStatus,
    RequestType,
    SubjectType,
    within,
)
from hesabketab.core.domain.tenancy_names import VisibleText, visible_text
from hesabketab.core.infra.retention import (
    DataRequestRepository,
    DataRequestRow,
    HoldRepository,
    HoldRow,
    PeriodRow,
    RetentionRepository,
)
from hesabketab.kernel.canonical import json_ready
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.installed import installed_modules
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = [
    "DataCopyOut",
    "DataDecisionIn",
    "DataExecutionIn",
    "DataPartOut",
    "DataRequestIn",
    "DataRequestOut",
    "DataSubjectService",
    "LegalHoldIn",
    "LegalHoldOut",
    "LegalHoldService",
    "RetentionClassOut",
    "RetentionClassesOut",
    "RetentionOverrideIn",
    "RetentionPolicyService",
]

log = structlog.get_logger(__name__)

_PERIOD, _HOLD, _REQUEST = "core.retention.manage", "core.legal_hold.manage", "core.data_request.manage"
MAX_COPIED_ROWS: Final = 5_000
_SHORTEST_REASON: Final = 5  # همان CHECK پایگاه داده
# تأیید یک درخواست قدیمی نباید کلید همیشگی دادهٔ یک شخص باشد
COPY_WINDOW: Final = timedelta(days=30)
ResourceType = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{1,40}\.[a-z][a-z0-9_]{1,62}$")]


class RetentionClassOut(Dto):
    code: str
    basis: str = Field(description="What the period counts from, for example `created_at`.")
    action: str
    legal: bool = Field(description="The period comes from the law and cannot be set here.")
    default_days: int | None
    min_days: int | None
    max_days: int | None
    override_days: int | None = Field(description="Period of this business. Null: the default applies.")
    set_by: UUID | None
    set_at: AwareDatetime | None
    row_version: int | None = Field(description="Send it in If-Match. Null: send If-None-Match: *.")

    @classmethod
    def from_row(cls, row: PeriodRow) -> Self:
        return cls(**{name: getattr(row, name) for name in cls.model_fields})


class RetentionClassesOut(Dto):
    classes: list[RetentionClassOut] = Field(max_length=500)


class RetentionOverrideIn(Dto):
    days: Annotated[StrictInt, Field(ge=1, le=36_500)]


class RetentionPolicyService:
    def __init__(self) -> None:
        self._rows = RetentionRepository()

    async def classes(self, uow: UnitOfWork) -> RetentionClassesOut:
        """دوره‌های قانونی، و دوره‌هایی که چیزی در این نصب از آن‌ها پیروی می‌کند. دوره‌ای که هیچ پاک‌سازی‌ای آن را نمی‌خواند
        نه دیده می‌شود و نه پذیرفته؛ وگرنه مشتری گمان می‌کرد داده‌اش زودتر پاک می‌شود."""
        followed = _followed()
        shown = [r for r in await self._rows.periods(uow) if r.legal or r.code in followed]
        return RetentionClassesOut(classes=[RetentionClassOut.from_row(r) for r in shown])

    async def set(
        self, uow: UnitOfWork, code: str, body: RetentionOverrideIn, expected_version: int | None
    ) -> RetentionClassOut:
        """دورهٔ غیرقانونی، از کف تا سقف کلاس (INV-RET-01، INV-RET-05). کوتاه کردن دوره با پاک‌سازی بعدی داده را پاک
        می‌کند."""
        by = await critical_actor(uow, _PERIOD)
        found = await self._rows.period(uow, code)
        if found is None or not (found.legal or code in _followed()):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        if found.legal:
            raise ProblemError(ErrorCode.RETENTION_LEGAL_CLASS)
        if not within(body.days, shortest=found.min_days, longest=found.max_days):
            wrong = FieldError(pointer="/days", code=ErrorCode.RETENTION_PERIOD_OUT_OF_RANGE)
            raise ProblemError(ErrorCode.RETENTION_PERIOD_OUT_OF_RANGE, errors=[wrong])
        row = await self._rows.put(uow, code, days=body.days, by=by, expected_version=expected_version)
        if row is None:
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        change = {"class": code, "days": body.days, "before": found.override_days or found.default_days}
        uow.record_audit(AuditEntry(action="core.retention.changed", resource_type=_table("override"), details=change))
        return RetentionClassOut.from_row(row)


def _followed() -> frozenset[str]:
    modules = installed_modules()
    hooks: list[RetentionHook] = [modules.resolve(ref)() for spec in modules for ref in spec.retention]
    return SHARED_PURGE.union(*(hook.classes().values() for hook in hooks))


# ---------------------------------------------------------------- توقیف قانونی


def _reason(value: str) -> str:
    if len(content := visible_text(value)) < _SHORTEST_REASON:
        raise ValueError(f"give a reason of at least {_SHORTEST_REASON} characters")
    return content


class LegalHoldIn(Dto):
    """توقیف از همین لحظه است و بعداً فقط آزاد می‌شود."""

    scope: HoldScope
    company_id: UUID | None = None
    resource_type: ResourceType | None = Field(default=None, description="`schema.table` of the record.")
    resource_id: UUID | None = None
    subject_type: SubjectType | None = None
    subject_id: UUID | None = None
    reason: Annotated[str, Field(min_length=5, max_length=500), AfterValidator(_reason)]

    @model_validator(mode="after")
    def _one_target(self) -> Self:
        given = {
            "company": self.company_id is not None,
            "resource": self.resource_type is not None and self.resource_id is not None,
            "subject": self.subject_type is not None and self.subject_id is not None,
        }
        partial = (self.resource_type is None) != (self.resource_id is None) or (
            (self.subject_type is None) != (self.subject_id is None)
        )
        if partial or {name for name, there in given.items() if there} != {self.scope} - {"tenant"}:
            raise ValueError("give the target of this scope and nothing else")
        return self


class LegalHoldOut(Dto):
    id: UUID
    scope: HoldScope
    company_id: UUID | None
    resource_type: str | None
    resource_id: UUID | None
    subject_type: SubjectType | None
    subject_id: UUID | None
    reason: str
    placed_by: UUID | None = Field(description="Null when the platform placed it.")
    placed_at: AwareDatetime
    released_at: AwareDatetime | None
    released_by: UUID | None

    @classmethod
    def from_row(cls, row: HoldRow | Mapping[Any, Any]) -> Self:
        pick = row.__getitem__ if isinstance(row, Mapping) else lambda name: getattr(row, name)
        return cls(**{name: pick(name) for name in cls.model_fields})


class LegalHoldService:
    def __init__(self) -> None:
        self._rows = HoldRepository()

    def listing(self, uow: UnitOfWork) -> Select[Any]:
        return self._rows.listing(uow)

    async def place(self, uow: UnitOfWork, body: LegalHoldIn) -> LegalHoldOut:
        by = await critical_actor(uow, _HOLD)
        await self._rows.lock_for_change(uow)
        row = await self._rows.add(uow, {**body.model_dump(), "placed_by": by})
        self._record(uow, "core.legal_hold.placed", row)
        return LegalHoldOut.from_row(row)

    async def release(self, uow: UnitOfWork, hold_id: UUID) -> LegalHoldOut:
        by = await critical_actor(uow, _HOLD)
        row = await self._rows.get(uow, hold_id, lock=True)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        if row.released_at is not None:
            raise ProblemError(ErrorCode.LEGAL_HOLD_FIXED)
        row = await self._rows.release(uow, hold_id, by)
        self._record(uow, "core.legal_hold.released", row)
        return LegalHoldOut.from_row(row)

    @staticmethod
    def _record(uow: UnitOfWork, action: str, row: HoldRow) -> None:
        uow.record_audit(
            AuditEntry(
                action=action,
                resource_type=_table("legal_hold"),
                resource_id=row.id,
                company_id=row.company_id,
                reason=row.reason if row.released_at is None else None,
                details={"scope": row.scope},
            )
        )


# ---------------------------------------------------------------- درخواست دادهٔ شخصی


class DataRequestIn(Dto):
    subject_type: SubjectType
    subject_id: UUID
    request_type: RequestType
    requested_via: Literal["tenant_admin", "data_subject"] = Field(
        default="tenant_admin", description="`data_subject`: the person asked for it."
    )


class DataDecisionIn(Dto):
    note: VisibleText | None = Field(default=None, max_length=500)


class DataExecutionIn(Dto):
    note: VisibleText | None = Field(
        default=None, max_length=500, description="For `rectify`: what was corrected, without the data itself."
    )


class DataRequestOut(Dto):
    id: UUID
    subject_type: SubjectType
    subject_id: UUID
    request_type: RequestType
    status: RequestStatus
    requested_via: RequestedVia
    requested_by: UUID
    approved_by: UUID | None
    decision_note: str | None
    plan: list[DataLocation] = Field(max_length=1000, description="Filled at approval: where the data is.")
    result: dict[str, JsonValue] | None = Field(description="Counts and reasons, never the data itself.")
    received_at: AwareDatetime
    decided_at: AwareDatetime | None
    completed_at: AwareDatetime | None

    @classmethod
    def from_row(cls, row: DataRequestRow | Mapping[Any, Any]) -> Self:
        pick = row.__getitem__ if isinstance(row, Mapping) else lambda name: getattr(row, name)
        return cls(**{name: pick(name) for name in cls.model_fields})


class DataPartOut(Dto):
    module: str
    table: str
    total: int
    rows: list[dict[str, JsonValue]] = Field(max_length=MAX_COPIED_ROWS, description="The newest rows first.")


class DataCopyOut(Dto):
    """نسخهٔ دادهٔ شخص. اگر `total` از شمار ردیف‌ها بیشتر باشد بقیه از فهرست خود همان بخش گرفته می‌شود."""

    request_id: UUID
    subject_type: SubjectType
    subject_id: UUID
    parts: list[DataPartOut] = Field(max_length=1000)


class DataSubjectService:
    """چرخهٔ درخواست. کسی که ثبت کرده تأیید نمی‌کند (INV-RET-03) و برنامه هنگام تأیید از همهٔ ماژول‌ها ساخته می‌شود."""

    def __init__(self, *, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self._rows = DataRequestRepository()
        self._holds = HoldRepository()

    def listing(self, uow: UnitOfWork) -> Select[Any]:
        return self._rows.listing(uow)

    async def get(self, uow: UnitOfWork, request_id: UUID) -> DataRequestOut:
        return DataRequestOut.from_row(await self._found(uow, request_id))

    async def receive(self, uow: UnitOfWork, body: DataRequestIn) -> DataRequestOut:
        by = await critical_actor(uow, _REQUEST)
        subject = DataSubject(body.subject_type, body.subject_id)
        if not await _located(uow, subject):
            unknown = FieldError(pointer="/subject_id", code=ErrorCode.REFERENCE_NOT_FOUND)
            raise ProblemError(ErrorCode.REFERENCE_NOT_FOUND, errors=[unknown])
        row = await self._rows.add(uow, {**body.model_dump(), "requested_by": by})
        self._record(uow, "received", row)
        return DataRequestOut.from_row(row)

    async def approve(self, uow: UnitOfWork, request_id: UUID, body: DataDecisionIn) -> DataRequestOut:
        by, row = await self._decide(uow, request_id, by_another=True)
        plan = await _located(uow, DataSubject(row.subject_type, row.subject_id))
        if row.status == "received":
            await self._rows.set(uow, request_id, {"status": "in_review"})
        decision = {"status": "approved", "approved_by": by, "decision_note": body.note}
        row = await self._rows.set(uow, request_id, {**decision, "plan": json_ready(plan)})
        self._record(uow, "approved", row)
        return DataRequestOut.from_row(row)

    async def reject(self, uow: UnitOfWork, request_id: UUID, body: DataDecisionIn) -> DataRequestOut:
        """رد کردن را خود ثبت‌کننده هم می‌تواند؛ مثل پس گرفتن درخواست."""
        _, row = await self._decide(uow, request_id)
        row = await self._rows.set(uow, request_id, {"status": "rejected", "decision_note": body.note})
        self._record(uow, "rejected", row)
        return DataRequestOut.from_row(row)

    async def execute(self, uow: UnitOfWork, request_id: UUID, body: DataExecutionIn) -> DataRequestOut:
        await critical_actor(uow, _REQUEST)
        row = await self._found(uow, request_id, lock=True)
        if row.status != "approved":
            raise ProblemError(ErrorCode.DATA_REQUEST_STATE_INVALID)
        subject = DataSubject(row.subject_type, row.subject_id)
        result: dict[str, Any] = {} if body.note is None else {"note": body.note}
        if row.request_type == "erase":
            result |= json_ready(await self._erase(uow, subject, [DataLocation.model_validate(p) for p in row.plan]))
        elif row.request_type in {"access", "export"}:
            result["located"] = sum(p["rows"] for p in row.plan)
        row = await self._rows.set(uow, request_id, {"status": "completed", "result": result})
        self._record(uow, "completed", row)
        event = DataRequestCompleted(request_id=row.id, request_type=row.request_type)
        uow.record_event(event, aggregate_type=_table("data_subject_request"), aggregate_id=row.id)
        return DataRequestOut.from_row(row)

    async def read(self, uow: UnitOfWork, request_id: UUID) -> DataCopyOut:
        """دادهٔ شخص برای تحویل به خودش؛ فقط پس از تأیید و اجرا و تا سی روز. هر بار خواندن ردیف ممیزی دارد."""
        await critical_actor(uow, _REQUEST)
        row = await self._found(uow, request_id)
        ready = row.status == "completed" and row.request_type in {"access", "export"}
        if not ready or row.completed_at is None or self._clock.now() > row.completed_at + COPY_WINDOW:
            raise ProblemError(ErrorCode.DATA_REQUEST_STATE_INVALID)
        subject = DataSubject(row.subject_type, row.subject_id)
        parts: list[DataPartOut] = []
        for hook in _hooks(subject.type):
            for place in await hook.locate(uow, subject):
                found = await hook.read(uow, subject, place.table, limit=MAX_COPIED_ROWS)
                parts.append(
                    DataPartOut(module=place.module, table=place.table, total=place.rows, rows=json_ready(found))
                )
        self._record(uow, "read", row)
        return DataCopyOut(request_id=row.id, subject_type=subject.type, subject_id=subject.id, parts=parts)

    async def _erase(self, uow: UnitOfWork, subject: DataSubject, plan: Sequence[DataLocation]) -> ErasureResult:
        """توقیف پس از تأیید هم جلوی حذف را می‌گیرد؛ قفل اشتراکی، توقیف هم‌زمان را پشت همین تراکنش نگه می‌دارد."""
        blocked = await self._holds.lock_for_purge(uow)
        if blocked or await self._holds.on_subject(uow, subject.type, subject.id):
            raise ProblemError(ErrorCode.LEGAL_HOLD_ACTIVE)
        erased: list[DataLocation] = []
        kept: list[DataLocation] = []
        for hook in _hooks(subject.type):
            part = await hook.apply(uow, subject, [p for p in plan if p.module == hook.module])
            erased.extend(part.erased)
            kept.extend(part.kept)
        return ErasureResult(erased=erased, kept=kept)

    async def _decide(
        self, uow: UnitOfWork, request_id: UUID, *, by_another: bool = False
    ) -> tuple[UUID, DataRequestRow]:
        by = await critical_actor(uow, _REQUEST)
        row = await self._found(uow, request_id, lock=True)
        if row.status not in {"received", "in_review"}:
            raise ProblemError(ErrorCode.DATA_REQUEST_STATE_INVALID)
        if by_another and row.requested_by == by:
            raise ProblemError(ErrorCode.DATA_REQUEST_OWN_DECISION)
        return by, row

    async def _found(self, uow: UnitOfWork, request_id: UUID, *, lock: bool = False) -> DataRequestRow:
        row = await self._rows.get(uow, request_id, lock=lock)
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return row

    @staticmethod
    def _record(uow: UnitOfWork, action: str, row: DataRequestRow) -> None:
        uow.record_audit(
            AuditEntry(
                action=f"core.data_request.{action}",
                resource_type=_table("data_subject_request"),
                resource_id=row.id,
                details={"request_type": row.request_type, "subject_type": row.subject_type},
            )
        )


def _hooks(subject_type: SubjectType) -> list[ErasureHook]:
    modules = installed_modules()
    hooks: list[ErasureHook] = [modules.resolve(ref)() for spec in modules for ref in spec.erasure]
    found = [hook for hook in hooks if subject_type in hook.subject_types]
    if not found:
        raise ProblemError(ErrorCode.DATA_REQUEST_SUBJECT_UNSUPPORTED)
    return found


async def _located(uow: UnitOfWork, subject: DataSubject) -> list[DataLocation]:
    return [place for hook in _hooks(subject.type) for place in await hook.locate(uow, subject)]


def _table(name: str) -> str:
    return f"core.{'retention_override' if name == 'override' else name}"
