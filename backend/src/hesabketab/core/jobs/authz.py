"""مشترک `core.authz.cache_invalidate` (۰۲ §۵.۳): کش نقش‌های عوض‌شده در فرایند worker همان لحظه خالی می‌شود.

درستی به این وابسته نیست: کلید کش نسخهٔ نقش را دارد و هر فرایند در درخواست بعدی نسخهٔ تازه را می‌خواند. این‌جا فقط ردیف‌های
بی‌مصرف کنار می‌روند.
"""

from __future__ import annotations

from hesabketab.contracts.events import EventEnvelope
from hesabketab.contracts.events.core import AuthzChanged
from hesabketab.core.infra.authz import AUTHZ_CACHE
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = ["forget_changed_roles"]


async def forget_changed_roles(uow: UnitOfWork, event: EventEnvelope) -> None:
    changed = AuthzChanged.model_validate(event.payload)
    if changed.scope == "role":
        AUTHZ_CACHE.drop(uow.tenant_id, changed.ids)
