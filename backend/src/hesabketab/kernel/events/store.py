"""همهٔ SQL تحویل رویداد (۰۱ §۴-۲ و §۵-۷).

برداشتن، تمدید و پس دادن lease با `hk_dispatcher` است و پایان تحویل با `hk_app` درون `WriteScope.delivery`.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import ARRAY, Integer, Text, text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from hesabketab.contracts.events import EventEnvelope
from hesabketab.kernel.canonical import canonical_json
from hesabketab.kernel.db.fn import DbFn
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.jobs.functions import EXECUTOR_ALLOWED, on_connection

__all__ = ["DELIVERY_LEASE", "OUTBOX_CLAIM", "ClaimedDelivery", "DeliveryStore"]

DELIVERY_LEASE = timedelta(seconds=60)


@dataclass(frozen=True, slots=True)
class _ClaimedRow:
    tenant_id: UUID
    event_id: UUID
    subscriber: str
    event_seq: int
    attempts: int


@dataclass(frozen=True, slots=True)
class ClaimedDelivery(_ClaimedRow):
    """`owner` نام همین برداشت در `lease_owner` است و کار توکن قفل را می‌کند: پایگاه داده برای تحویل توکن جدا ندارد، و
    برداشت دوبارهٔ همان کارگر باید اجرای پیشین خودش را هم از نوشتن بازدارد.
    """

    owner: str


OUTBOX_CLAIM = DbFn(
    "core.outbox_claim",
    {
        "p_subscribers": ARRAY(Text()),
        "p_worker": Text(),
        "p_n": Integer(),
        "p_lease_seconds": Integer(),
        "p_per_tenant": Integer(),
    },
    _ClaimedRow,
    many=True,
)
_OWNED = """(d.tenant_id, d.event_id, d.subscriber, d.lease_owner) IN (
         SELECT * FROM unnest(CAST(:tenants AS uuid[]), CAST(:events AS uuid[]), CAST(:subscribers AS text[]),
                              CAST(:owners AS text[])))
     AND d.status = 'running'"""
_PUT_BACK = """
         last_error = CAST(:error AS jsonb), next_attempt_at = now() + CAST(:delay AS interval),
         lease_owner = NULL, lease_expires_at = NULL"""
_LOCK = text(f"""
  SELECT d.event_id FROM core.outbox_delivery d
   WHERE d.tenant_id = core.current_tenant_id() AND {_OWNED} FOR UPDATE""")  # noqa: S608 — تکه‌های ثابت
_EVENT = text("""
  SELECT id, event_type AS type, event_version AS version, tenant_id, company_id, aggregate_type, aggregate_id,
         occurred_at, actor_user_id, request_id, payload
    FROM core.outbox_event WHERE tenant_id = core.current_tenant_id() AND id = ANY (CAST(:ids AS uuid[]))
   ORDER BY seq""")
_DONE = text(f"""
  UPDATE core.outbox_delivery d SET status = 'done', done_at = now(), lease_owner = NULL, lease_expires_at = NULL
   WHERE d.tenant_id = core.current_tenant_id() AND {_OWNED}
  RETURNING d.event_id""")  # noqa: S608
_SETTLE = text(f"""
  UPDATE core.outbox_delivery d SET status = :status, attempts = attempts - :refund, {_PUT_BACK}
   WHERE d.tenant_id = core.current_tenant_id() AND {_OWNED}
  RETURNING d.event_id""")  # noqa: S608
_RENEW = text(f"""
  UPDATE core.outbox_delivery d SET lease_expires_at = now() + CAST(:lease AS interval)
   WHERE {_OWNED}
  RETURNING d.tenant_id, d.event_id""")  # noqa: S608
_RETURN = text(f"""
  UPDATE core.outbox_delivery d SET status = 'pending', attempts = attempts - 1, {_PUT_BACK}
   WHERE {_OWNED}
  RETURNING d.tenant_id, d.event_id""")  # noqa: S608


def _keys(deliveries: Sequence[ClaimedDelivery]) -> dict[str, Any]:
    return {
        "tenants": [d.tenant_id for d in deliveries],
        "events": [d.event_id for d in deliveries],
        "subscribers": [d.subscriber for d in deliveries],
        "owners": [d.owner for d in deliveries],
    }


class DeliveryStore:
    """`worker` نام یکتای همین فرایند است؛ هر برداشت با افزودن یک نشان به آن، صاحب lease خود را می‌سازد."""

    def __init__(self, dispatcher: AsyncEngine, *, worker: str, lease: timedelta = DELIVERY_LEASE) -> None:
        self._engine = dispatcher
        self.worker = worker
        self.lease = lease

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[AsyncConnection]:
        async with self._engine.begin() as conn:
            yield conn

    async def claim(self, subscribers: Sequence[str], *, limit: int, per_tenant: int = 10) -> list[ClaimedDelivery]:
        if not subscribers or limit < 1:
            return []
        owner = f"{self.worker}/{secrets.token_hex(4)}"
        async with self.begin() as conn:
            rows = await conn.execute(
                OUTBOX_CLAIM.statement,
                {
                    "p_subscribers": list(subscribers),
                    "p_worker": owner,
                    "p_n": limit,
                    "p_lease_seconds": int(self.lease.total_seconds()),
                    "p_per_tenant": per_tenant,
                },
            )
            return [ClaimedDelivery(**row, owner=owner) for row in rows.mappings()]

    async def renew(self, deliveries: Sequence[ClaimedDelivery]) -> list[ClaimedDelivery]:
        """lease را از نو می‌شمارد و فقط تحویل‌هایی را برمی‌گرداند که هنوز مال همین برداشت‌اند."""
        async with self.begin() as conn:
            rows = await conn.execute(_RENEW, _keys(deliveries) | {"lease": self.lease})
            held = {(row.tenant_id, row.event_id) for row in rows}
        return [d for d in deliveries if (d.tenant_id, d.event_id) in held]

    async def put_back(
        self, deliveries: Sequence[ClaimedDelivery], *, error: Mapping[str, Any], delay: timedelta
    ) -> set[UUID]:
        """تحویل‌هایی که نوبتشان نرسید بی شمردن تلاش به صف برمی‌گردند؛ از هر مستأجر و با یک دستور، مثل درو."""
        if not deliveries:
            return set()
        params = _keys(deliveries) | {"error": canonical_json(dict(error)), "delay": delay}
        async with self.begin() as conn:
            return {row.event_id for row in await conn.execute(_RETURN, params)}

    async def subscriber_allowed(self, conn: AsyncConnection, subscriber: str, status: str) -> bool:
        allowed = await on_connection(conn, EXECUTOR_ALLOWED, p_kind="subscriber", p_name=subscriber, p_status=status)
        return bool(allowed)

    # ---------------------------------------------------------------- درون UnitOfWork (hk_app)

    async def lock(self, uow: UnitOfWork, delivery: ClaimedDelivery) -> bool:
        """نخستین دستور تراکنش اجرا؛ False یعنی lease از دست رفته و هیچ اثری نباید ثبت شود."""
        return await uow.session.scalar(_LOCK, _keys([delivery])) is not None

    async def events(self, uow: UnitOfWork, event_ids: Sequence[UUID]) -> list[EventEnvelope]:
        """به ترتیب `seq`."""
        rows = await uow.session.execute(_EVENT, {"ids": list(event_ids)})
        return [EventEnvelope.model_validate(dict(row)) for row in rows.mappings()]

    async def done(self, uow: UnitOfWork, deliveries: Sequence[ClaimedDelivery]) -> set[UUID]:
        """فقط تحویل‌هایی `done` می‌شوند که هنوز مال همین برداشت‌اند؛ شناسهٔ رویداد همان‌ها برمی‌گردد."""
        return set((await uow.session.scalars(_DONE, _keys(deliveries))).all())

    async def settle(
        self,
        uow: UnitOfWork,
        deliveries: Sequence[ClaimedDelivery],
        *,
        dead: bool,
        error: Mapping[str, Any],
        delay: timedelta = timedelta(0),
        refund: bool = False,
    ) -> set[UUID]:
        params = _keys(deliveries) | {
            "status": "dead" if dead else "pending",
            "refund": int(refund),
            "error": canonical_json(dict(error)),
            "delay": delay,
        }
        return set((await uow.session.scalars(_SETTLE, params)).all())
