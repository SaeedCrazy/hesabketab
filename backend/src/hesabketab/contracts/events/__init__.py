"""رویداد دامنه (۰۱ §۵-۴): نام `<module>.<aggregate>.<verb_past>`، پاکت و پایهٔ payload.

اسکیمای رویداد هر ماژول در `contracts.events.<module>` می‌آید (از فاز ۱). درون یک `VERSION` فقط فیلد اختیاری اضافه
می‌شود؛ تغییر ناسازگار یعنی `VERSION + 1` و یک upcaster.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import ClassVar
from uuid import UUID

from pydantic import Field, JsonValue

from hesabketab.contracts.dto import Dto

__all__ = ["EVENT_TYPE_RE", "DomainEvent", "EventEnvelope"]

EVENT_TYPE_RE = re.compile(r"^[a-z][a-z_]*\.[a-z][a-z_]*\.[a-z][a-z_]*$")


class EventEnvelope(Dto):
    id: UUID  # uuidv7 = core.outbox_event.id = webhook-id
    type: str = Field(pattern=EVENT_TYPE_RE.pattern)
    version: int = Field(ge=1)
    tenant_id: UUID
    company_id: UUID | None
    aggregate_type: str
    aggregate_id: UUID
    occurred_at: datetime  # UTC، زمان تراکنش
    actor_user_id: UUID | None
    request_id: str | None
    payload: dict[str, JsonValue]


class DomainEvent(Dto):
    """پایهٔ همهٔ payloadها در `contracts.events.<module>`."""

    EVENT_TYPE: ClassVar[str]
    VERSION: ClassVar[int] = 1
    SUBSCRIBABLE: ClassVar[bool] = True  # False: پیامی که خودش گیرنده دارد و مشتری آن را برای webhook انتخاب نمی‌کند
