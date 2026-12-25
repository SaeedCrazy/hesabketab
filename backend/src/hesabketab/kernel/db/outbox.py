"""نوشتن رویداد دامنه در `core.outbox_event` (۰۱ §۴-۲، §۵-۴). تحویل‌ها را تریگر `outbox_fanout` می‌سازد؛ رله کار worker
است.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from hesabketab.contracts.events import EVENT_TYPE_RE, DomainEvent
from hesabketab.kernel.canonical import canonical_json, jcs
from hesabketab.kernel.context import RequestContext

__all__ = ["WAKE_CHANNEL", "PendingEvent", "insert_events", "pending_event"]

WAKE_CHANNEL = "hk_wake"


@dataclass(frozen=True, slots=True)
class PendingEvent:
    event_type: str
    version: int
    aggregate_type: str
    aggregate_id: UUID
    company_id: UUID | None
    payload: str  # JSON متعارف؛ همان لحظهٔ ثبت منجمد می‌شود


def pending_event(
    event: DomainEvent, *, aggregate_type: str, aggregate_id: UUID, company_id: UUID | None
) -> PendingEvent:
    if not EVENT_TYPE_RE.fullmatch(event.EVENT_TYPE):
        raise ValueError(f"invalid event type {event.EVENT_TYPE!r}")
    payload = event.model_dump(mode="json")
    jcs(payload)  # مشترک uplink همین را امضا می‌کند: عدد اعشاری و عدد بیرون از ±(۲^۵۳−۱) همین‌جا رد می‌شود، نه هنگام ارسال
    return PendingEvent(
        event_type=event.EVENT_TYPE,
        version=event.VERSION,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        company_id=company_id,
        payload=canonical_json(payload),
    )


# بیدارباش worker در همان دستور است: شمارنده‌های پرکار (شمارهٔ عطف) تا COMMIT قفل‌اند و هر رفت‌وبرگشت همه را نگه می‌دارد.
# خود پیام را PostgreSQL فقط پس از COMMIT می‌فرستد
_INSERT = text("""
  WITH written AS (
    INSERT INTO core.outbox_event
           (tenant_id, event_type, event_version, aggregate_type, aggregate_id, company_id, payload, headers,
            actor_user_id, request_id)
    SELECT core.current_tenant_id(), r.event_type, r.event_version, r.aggregate_type, r.aggregate_id, r.company_id,
           CAST(r.payload AS jsonb), CAST(:headers AS jsonb), CAST(:actor_user_id AS uuid), :request_id
      FROM jsonb_to_recordset(CAST(:rows AS jsonb))
           AS r(ord integer, event_type text, event_version smallint, aggregate_type text, aggregate_id uuid,
                company_id uuid, payload text)
     ORDER BY r.ord
    RETURNING 1)
  SELECT pg_notify(:channel, :cell) FROM written LIMIT 1""")


async def insert_events(
    session: AsyncSession, ctx: RequestContext, events: Sequence[PendingEvent], *, causation_id: UUID | None
) -> None:
    """همهٔ رویدادها با یک دستور و به همان ترتیب ثبت (`seq` با ORDER BY داده می‌شود)، و بیدار کردن worker سلول."""
    if ctx.tenant is None:
        raise RuntimeError("an event belongs to a tenant")
    headers = {"correlation_id": ctx.request_id} | ({"causation_id": causation_id} if causation_id else {})
    rows = [
        {
            "ord": index,
            "event_type": e.event_type,
            "event_version": e.version,
            "aggregate_type": e.aggregate_type,
            "aggregate_id": e.aggregate_id,
            "company_id": e.company_id,
            "payload": e.payload,
        }
        for index, e in enumerate(events)
    ]
    await session.execute(
        _INSERT,
        {
            "headers": canonical_json(headers),
            "actor_user_id": ctx.principal.user_id,
            "request_id": ctx.request_id,
            "rows": canonical_json(rows),
            "channel": WAKE_CHANNEL,
            "cell": ctx.tenant.cell_id,
        },
    )
