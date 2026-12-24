"""رویدادهای ماژول rules."""

from __future__ import annotations

from typing import ClassVar
from uuid import UUID

from pydantic import AwareDatetime

from hesabketab.contracts.events import DomainEvent

__all__ = ["RulesGoldenFailed", "RulesPackageActivated"]


class RulesPackageActivated(DomainEvent):
    """بستهٔ قواعد تازه‌ای در این سلول فعال شد؛ یک رونوشت برای هر مستأجر زنده. aggregate خود بسته است.

    ردیف را `rules.package_fanout` می‌سازد، نه `uow.record_event`: فعال‌سازی سراسری است و مستأجر ندارد.
    """

    EVENT_TYPE: ClassVar[str] = "rules.package.activated"

    package_id: UUID
    code: str
    version: str
    seq: int
    package_event_id: UUID
    activated_at: AwareDatetime


class RulesGoldenFailed(DomainEvent):
    """آزمون طلایی یک بستهٔ فعال روی نسخهٔ تازهٔ برنامه درست نبود (INV-CMP-08): تأیید حقوق با این بسته بسته است.

    ردیف را `rules.golden_failure_fanout` می‌سازد: یک رونوشت برای هر مستأجر زنده و هر نسخهٔ برنامه. aggregate بسته است.
    """

    EVENT_TYPE: ClassVar[str] = "rules.golden.failed"

    package_id: UUID
    code: str
    version: str
    golden_run_id: UUID
    engine_version: str
    total: int
    failed: int
