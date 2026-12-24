"""مشترک `rules.golden_notice`: مالکان می‌دانند قواعد قانونی پس از به‌روزرسانی درست کار نکرد (۰۷ §۵-۳؛ INV-CMP-08)."""

from __future__ import annotations

from hesabketab.contracts.events import EventEnvelope
from hesabketab.contracts.events.rules import RulesGoldenFailed
from hesabketab.core.api import NotificationService, ResourceRef
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["tell_owners"]


async def tell_owners(uow: UnitOfWork, event: EventEnvelope) -> None:
    failed = RulesGoldenFailed.model_validate(event.payload)
    await NotificationService().notify_owners(
        uow,
        category="rules.golden_failed",
        template_code="rules.golden_failed",
        params={"code": failed.code, "version": failed.version},
        resource=ResourceRef("rules.package", failed.package_id),
        dedupe_key=f"rules.golden_failed:{failed.package_id}:{failed.engine_version}",
    )
