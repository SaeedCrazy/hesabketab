"""مجوزسنج آزمون با دامنهٔ جدا برای هر مجوز، همان‌گونه که سنجش واقعی است: «خواندن در شرکت الف» و «خروجی همه‌جا»."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

import pytest

from hesabketab import registry
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeFilter, ScopeRef, configure_authorizer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = ["Grants", "PermissionScopes", "allow_scopes"]

type Grants = Mapping[str, ScopeFilter]


class PermissionScopes:
    def __init__(self, grants: Grants) -> None:
        self.grants = grants

    async def require(self, uow: UnitOfWork, permission: str, scope: ScopeRef) -> None:
        if permission not in self.grants or not self.grants[permission].allows(scope):
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)

    async def scope_filter(self, uow: UnitOfWork, permission: str) -> ScopeFilter:
        if permission not in self.grants:
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
        return self.grants[permission]

    async def holds(self, uow: UnitOfWork, permission: str, scope: ScopeRef | None = None) -> bool:
        return permission in self.grants and (scope is None or self.grants[permission].allows(scope))


def allow_scopes(allow: Callable[..., Any], monkeypatch: pytest.MonkeyPatch, grants: Mapping[str, UUID | None]) -> None:
    """هر مجوز یا در یک شرکت (`company_id`) یا همه‌جا (`None`).

    `allow` همان fixture «allow_permissions» است و در پایان آزمون مجوزسنج فرایند را برمی‌گرداند.
    """
    allow(grants)
    authorizer = PermissionScopes(
        {
            name: ScopeFilter.unrestricted()
            if company is None
            else ScopeFilter(({"company_id": frozenset({company})},))
            for name, company in grants.items()
        }
    )
    configure_authorizer(authorizer)
    monkeypatch.setattr(registry, "configure_authorizer", lambda _: authorizer)
