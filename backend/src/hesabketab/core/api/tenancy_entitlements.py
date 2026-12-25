"""دروازهٔ حق استفاده و فهرست ویژگی‌های فعال (D-P09؛ درگاه‌های `entitlement_gate` و `feature_source`).

سقف سخت شمارشی (کاربر، دستگاه، شعبه، شرکت) را پایگاه داده در COMMIT اجبار می‌کند؛ این دروازه ماژول‌های خاموش را پیش از
شروع کار می‌بندد و سقف‌ها را برای نمایش و هشدار می‌دهد.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import override

from hesabketab.core.domain.tenancy import enabled_features, module_enabled
from hesabketab.core.infra.tenancy import EntitlementRepository
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.meta import FeatureSource
from hesabketab.kernel.ports import EntitlementGate

__all__ = ["TenantEntitlements"]


class TenantEntitlements(EntitlementGate, FeatureSource):
    def __init__(self) -> None:
        self._rows = EntitlementRepository()

    @override
    async def require_module(self, uow: UnitOfWork, module: str) -> None:
        if not module_enabled(await self._rows.all(uow), module):
            raise ProblemError(ErrorCode.ENTITLEMENT_MODULE_DISABLED, params={"module": module})

    @override
    async def limit(self, uow: UnitOfWork, key: str) -> int | None:
        """`None`: بی سقف یا کلیدی که حالت مطلوب نگفته است؛ ویژگی خاموش سقف صفر دارد."""
        found = (await self._rows.all(uow)).get(key)
        if found is None:
            return None
        return found.limit if found.enabled else 0

    @override
    async def features(self, uow: UnitOfWork) -> Sequence[str]:
        return enabled_features(await self._rows.all(uow))
