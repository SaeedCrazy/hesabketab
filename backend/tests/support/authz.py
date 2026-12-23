"""مجوزسنج آزمون: فقط مجوزهای داده‌شده را می‌پذیرد (و با `scopes` فقط در همان دامنه)."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from uuid import UUID

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeFilter, ScopeRef
from hesabketab.kernel.http.errors import ErrorCode, ProblemError


class AllowPermissions:
    def __init__(self, permissions: Collection[str], *, scopes: Mapping[str, Collection[UUID]] | None = None) -> None:
        self.permissions = frozenset(permissions)
        self.filter = ScopeFilter(grants=({dim: frozenset(ids) for dim, ids in (scopes or {}).items()},))
        self.checked: list[tuple[str, ScopeRef | None]] = []

    async def require(self, uow: UnitOfWork, permission: str, scope: ScopeRef) -> None:
        self.checked.append((permission, scope))
        if permission not in self.permissions or not self.filter.allows(scope):
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)

    async def scope_filter(self, uow: UnitOfWork, permission: str) -> ScopeFilter:
        self.checked.append((permission, None))
        if permission not in self.permissions:
            raise ProblemError(ErrorCode.AUTH_FORBIDDEN)
        return self.filter
