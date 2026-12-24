"""خواندن و نوشتن endpoint و تحویل webhook (۰۱ §۴-۴).

ترتیب قفل همه‌جا یکی است: اول endpoint، بعد تحویل‌هایش.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, Row, Select, and_, func, select, text, update
from sqlalchemy.dialects.postgresql import insert

from hesabketab.core.infra.tables_webhooks import SENT_EVENT, WEBHOOK_DELIVERY, WEBHOOK_ENDPOINT
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["REMOVED", "DueDelivery", "EndpointRow", "EventRow", "WebhookRepository"]

REMOVED = "removed"  # `disabled_reason` مقصدی که مدیر حذف کرده است؛ دیگر هیچ‌جا دیده نمی‌شود
_E, _D, _V = WEBHOOK_ENDPOINT.c, WEBHOOK_DELIVERY.c, SENT_EVENT.c
_LIMIT_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('core.webhook_endpoint:' || :tenant, 0))")


@dataclass(frozen=True, slots=True)
class EndpointRow:
    id: UUID
    url: str = field(repr=False)  # گاهی خودش راز دارد
    description: str | None
    event_types: list[str]
    api_version: str
    status: str
    disabled_reason: str | None
    secret_sealed: bytes = field(repr=False)
    secret_prev_sealed: bytes | None = field(repr=False)
    secret_prev_expires_at: datetime | None
    failure_streak: int
    first_failure_at: datetime | None
    allow_private_network: bool
    created_by: UUID
    created_at: datetime
    updated_at: datetime
    row_version: int


@dataclass(frozen=True, slots=True)
class DueDelivery:
    id: UUID
    endpoint_id: UUID
    event_id: UUID
    status: str
    attempts: int
    lease_owner: str | None
    created_at: datetime
    is_due: bool
    is_leased: bool


@dataclass(frozen=True, slots=True)
class EventRow:
    id: UUID
    event_type: str
    company_id: UUID | None
    payload: dict[str, Any]
    occurred_at: datetime


_ENDPOINT = tuple(_E[f.name] for f in fields(EndpointRow))
_EVENT = tuple(_V[f.name] for f in fields(EventRow))


class WebhookRepository:
    # ------------------------------------------------------------ endpoint

    @staticmethod
    def endpoints(uow: UnitOfWork) -> Select[Any]:
        """بی ستون‌های راز؛ فهرست حتی مهرشدهٔ آن را هم نمی‌خواند."""
        return select(*(c for c in _ENDPOINT if not c.name.endswith("_sealed"))).where(
            _E.tenant_id == uow.tenant_id, _shown()
        )

    async def lock_limit(self, uow: UnitOfWork) -> None:
        """دو ساخت هم‌زمان از سقف نمی‌گذرند."""
        await uow.session.execute(_LIMIT_LOCK, {"tenant": str(uow.tenant_id)})

    async def count(self, uow: UnitOfWork) -> int:
        stmt = select(func.count()).select_from(WEBHOOK_ENDPOINT).where(_E.tenant_id == uow.tenant_id, _shown())
        return await uow.session.scalar(stmt) or 0

    async def add(self, uow: UnitOfWork, values: Mapping[str, Any]) -> EndpointRow:
        stmt = insert(WEBHOOK_ENDPOINT).values(tenant_id=uow.tenant_id, **values).returning(*_ENDPOINT)
        return EndpointRow(*(await uow.session.execute(stmt)).one())

    async def endpoint(self, uow: UnitOfWork, endpoint_id: UUID, *, lock: bool = False) -> EndpointRow | None:
        stmt = select(*_ENDPOINT).where(_E.tenant_id == uow.tenant_id, _E.id == endpoint_id)
        row = (await uow.session.execute(stmt.with_for_update() if lock else stmt)).one_or_none()
        return None if row is None else EndpointRow(*row)

    async def update_endpoint(self, uow: UnitOfWork, endpoint_id: UUID, values: Mapping[str, Any]) -> EndpointRow:
        stmt = update(WEBHOOK_ENDPOINT).where(_E.tenant_id == uow.tenant_id, _E.id == endpoint_id)
        return EndpointRow(*(await uow.session.execute(stmt.values(dict(values)).returning(*_ENDPOINT))).one())

    async def matching(self, uow: UnitOfWork, event_type: str) -> list[UUID]:
        stmt = select(_E.id).where(_E.tenant_id == uow.tenant_id, _E.status == "active", _E.event_types.any(event_type))
        return list((await uow.session.execute(stmt.order_by(_E.id))).scalars())

    # ------------------------------------------------------------ تحویل

    @staticmethod
    def deliveries(uow: UnitOfWork) -> Select[Any]:
        joined = WEBHOOK_DELIVERY.join(SENT_EVENT, and_(_V.tenant_id == _D.tenant_id, _V.id == _D.event_id))
        return select(*_shown_delivery(), _V.event_type).select_from(joined).where(_D.tenant_id == uow.tenant_id)

    async def delivery(self, uow: UnitOfWork, delivery_id: UUID) -> Row[Any] | None:
        return (await uow.session.execute(self.deliveries(uow).where(_D.id == delivery_id))).one_or_none()

    async def add_deliveries(self, uow: UnitOfWork, event_id: UUID, endpoints: Collection[UUID]) -> list[UUID]:
        """تحویل‌های تازه؛ هر (مقصد، رویداد) فقط یک ردیف دارد (INV-OBX-03)."""
        if not endpoints:
            return []
        rows = [{"tenant_id": uow.tenant_id, "endpoint_id": id_, "event_id": event_id} for id_ in endpoints]
        stmt = insert(WEBHOOK_DELIVERY).values(rows).on_conflict_do_nothing().returning(_D.id)
        return list((await uow.session.execute(stmt)).scalars())

    async def lock_delivery(self, uow: UnitOfWork, delivery_id: UUID) -> DueDelivery | None:
        """زمان‌ها با ساعت پایگاه داده سنجیده می‌شوند، همان ساعتی که کار صف را سررسید کرده است."""
        now = func.now()
        names = ("id", "endpoint_id", "event_id", "status", "attempts", "lease_owner", "created_at")
        stmt = select(
            *(_D[name] for name in names),
            _D.next_attempt_at <= now,
            func.coalesce(_D.lease_expires_at > now, False),
        ).where(_D.tenant_id == uow.tenant_id, _D.id == delivery_id)
        row = (await uow.session.execute(stmt.with_for_update())).one_or_none()
        return None if row is None else DueDelivery(*row)

    async def update_delivery(self, uow: UnitOfWork, delivery_id: UUID, values: Mapping[str, Any]) -> None:
        stmt = update(WEBHOOK_DELIVERY).where(_D.tenant_id == uow.tenant_id, _D.id == delivery_id)
        await uow.session.execute(stmt.values(dict(values)))

    async def start(self, uow: UnitOfWork, delivery: DueDelivery, owner: str, lease: timedelta) -> None:
        values = {"status": "running", "lease_owner": owner, "lease_expires_at": func.now() + lease}
        await self.update_delivery(uow, delivery.id, {**values, "attempts": delivery.attempts + 1})

    async def give_up(self, uow: UnitOfWork, endpoint_id: UUID, reason: str) -> int:
        """تحویل‌های منتظرِ مقصدی که دیگر نیست. تحویل در حال ارسال را کار خودش می‌بندد."""
        stmt = update(WEBHOOK_DELIVERY).where(*_waiting(uow, endpoint_id)).values(status="dead", last_error=reason)
        return len((await uow.session.execute(stmt.returning(_D.id))).all())

    async def is_quiet(self, uow: UnitOfWork, endpoint_id: UUID) -> bool:
        """هیچ پیامی در راه این مقصد نیست."""
        open_ = select(_D.id).where(
            _D.tenant_id == uow.tenant_id, _D.endpoint_id == endpoint_id, _D.status.in_(("pending", "running"))
        )
        return not await uow.session.scalar(select(open_.exists()))

    async def hurry(self, uow: UnitOfWork, endpoint_id: UUID, limit: int) -> list[UUID]:
        """قدیمی‌ترین تحویل‌های منتظر همین حالا سررسید می‌شوند؛ بقیه به نوبت خودشان می‌روند."""
        first = select(_D.id).where(*_waiting(uow, endpoint_id)).order_by(_D.created_at).limit(limit).with_for_update()
        stmt = update(WEBHOOK_DELIVERY).where(_D.id.in_(first)).values(next_attempt_at=func.now())
        return list((await uow.session.execute(stmt.returning(_D.id))).scalars())

    async def event(self, uow: UnitOfWork, event_id: UUID) -> EventRow | None:
        stmt = select(*_EVENT).where(_V.tenant_id == uow.tenant_id, _V.id == event_id)
        row = (await uow.session.execute(stmt)).one_or_none()
        return None if row is None else EventRow(*row)

    async def last_event(self, uow: UnitOfWork, event_type: str, aggregate_id: UUID) -> UUID:
        """رویدادی که همین تراکنش همین حالا نوشت؛ زمان آن همان `now()` تراکنش است و نمایه دارد."""
        stmt = select(_V.id).where(
            _V.tenant_id == uow.tenant_id,
            _V.occurred_at == func.now(),
            _V.event_type == event_type,
            _V.aggregate_id == aggregate_id,
        )
        found: UUID = (await uow.session.execute(stmt.order_by(_V.seq.desc()).limit(1))).scalar_one()
        return found


def _shown() -> ColumnElement[bool]:
    return _E.disabled_reason.is_distinct_from(REMOVED)


def _shown_delivery() -> list[ColumnElement[Any]]:
    hidden = {"tenant_id", "lease_owner", "lease_expires_at"}
    return [column for column in WEBHOOK_DELIVERY.c if column.name not in hidden]


def _waiting(uow: UnitOfWork, endpoint_id: UUID) -> tuple[ColumnElement[bool], ...]:
    return _D.tenant_id == uow.tenant_id, _D.endpoint_id == endpoint_id, _D.status == "pending"
