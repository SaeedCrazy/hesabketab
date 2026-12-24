"""رویدادهای ماژول core. هر ناحیه رویداد خودش را این‌جا می‌افزاید؛ درون یک `VERSION` فقط فیلد اختیاری اضافه می‌شود."""

from __future__ import annotations

from typing import ClassVar
from uuid import UUID

from hesabketab.contracts.events import DomainEvent

__all__ = ["JobDeadLettered"]


class JobDeadLettered(DomainEvent):
    """کاری پس از آخرین تلاش `dead` شد. aggregate همان کار است."""

    EVENT_TYPE: ClassVar[str] = "core.job.dead_lettered"

    job_id: UUID
    kind: str
    attempts: int
