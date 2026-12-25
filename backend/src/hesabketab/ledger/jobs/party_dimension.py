"""مشترک `ledger.party_dimension`: هر شخص یک مقدار بُعد دارد (۰۳ §۵-۱۵؛ ۰۴ D-M04؛ INV-LED-39).

ثبت سند هم مقدار شخص را در همان تراکنش می‌سازد، پس دیر رسیدن رویداد جلوی سند را نمی‌گیرد. تحویل دوباره چیزی عوض نمی‌کند.
"""

from __future__ import annotations

from typing import Annotated, Final
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

from hesabketab.contracts.events import EventEnvelope
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.ledger.api.dimensions import DimensionService
from hesabketab.ledger.infra.dimensions import DimensionRepository

__all__ = ["PARTY_EVENTS", "follow_party"]

CREATED: Final = "parties.party.created"
RENAMED: Final = "parties.party.renamed"
MERGED: Final = "parties.party.merged"
PARTY_EVENTS: Final = frozenset({CREATED, RENAMED, MERGED})
_MODULE, _TYPE = "parties", "party"

_dimensions = DimensionService()
_values = DimensionRepository()


class _Payload(BaseModel):
    """فقط فیلدهایی که این مشترک می‌خواند؛ فیلد تازهٔ رویداد آن را نمی‌شکند."""

    model_config = ConfigDict(frozen=True, extra="ignore")


class _Party(_Payload):
    party_id: UUID
    code: Annotated[str, StringConstraints(min_length=1, max_length=40)]
    name: Annotated[str, StringConstraints(min_length=1, max_length=300)]
    company_id: UUID | None = None


class _Merge(_Payload):
    loser_id: UUID
    winner_id: UUID


async def follow_party(uow: UnitOfWork, event: EventEnvelope) -> None:
    if event.type == MERGED:
        merge = _Merge.model_validate(event.payload)
        await _dimensions.merge(uow, await _value_of(uow, merge.loser_id), await _value_of(uow, merge.winner_id))
        return
    party = _Party.model_validate(event.payload)
    if event.type == RENAMED and (value_id := await _find(uow, party.party_id)) is not None:
        await _dimensions.rename(uow, value_id, party.name, code=party.code)
        return
    await _dimensions.ensure_value(
        uow,
        type_code=_TYPE,
        source_module=_MODULE,
        entity_id=party.party_id,
        code=party.code,
        name=party.name,
        company_id=party.company_id,
    )


async def _find(uow: UnitOfWork, party_id: UUID) -> UUID | None:
    """مقدار خود این شخص، نه برنده‌ای که در آن ادغام شده است."""
    kind = await _values.type_by_code(uow, _TYPE)
    row = None if kind is None else await _values.of_entity(uow, kind["id"], _MODULE, party_id)
    return None if row is None else row["id"]


async def _value_of(uow: UnitOfWork, party_id: UUID) -> UUID:
    value_id = await _find(uow, party_id)
    if value_id is None:  # رویداد ساخت این شخص هنوز نرسیده؛ تحویل دوباره پس از آن درست می‌شود
        raise LookupError(f"party {party_id} has no dimension value yet")
    return value_id
