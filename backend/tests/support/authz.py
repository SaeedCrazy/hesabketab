"""نقش و انتساب واقعی برای آزمون، و مجوزسنج ساختگی `AllowPermissions` برای آزمون چیزی که مجوز موضوعش نیست.

```python
role = new_role(db, tenant_a, "core.member.read")
assign(db, tenant_a, person.membership_id, role, company=[tenant_a.company_id])
```
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from tests.support.database import Database
from tests.support.tenants import SeedTenant

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeFilter, ScopeRef
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

DIMENSIONS = ("company", "branch", "warehouse", "cash_box", "pos_terminal", "cost_center", "project")


def role_id(db: Database, tenant: SeedTenant, code: str) -> UUID:
    """نقش آمادهٔ مستأجر."""
    with db.admin() as conn:
        row = conn.execute("SELECT id FROM core.role WHERE tenant_id = %s AND code = %s", (tenant.id, code)).fetchone()
    assert row is not None, code
    assert isinstance(row[0], UUID)
    return row[0]


def new_role(db: Database, tenant: SeedTenant, *permissions: str, name: str = "نقش آزمون") -> UUID:
    with db.admin() as conn:
        row = conn.execute(
            "INSERT INTO core.role (tenant_id, code, name) VALUES (%s, 'r_' || replace(uuidv7()::text, '-', ''), %s)"
            " RETURNING id",
            (tenant.id, name),
        ).fetchone()
        assert row is not None
        conn.execute(
            "INSERT INTO core.role_permission (tenant_id, role_id, permission_code) SELECT %s, %s, unnest(%s::text[])",
            (tenant.id, row[0], list(permissions)),
        )
    assert isinstance(row[0], UUID)
    return row[0]


def assign(
    db: Database,
    tenant: SeedTenant,
    membership_id: UUID,
    role: UUID | str,
    *,
    valid_from: datetime | None = None,
    valid_to: datetime | None = None,
    **scopes: Collection[UUID],
) -> UUID:
    """انتساب مستقیم در پایگاه داده. `role` شناسه یا کد نقش آماده است و `scopes` مثل `company=[...]`."""
    role = role_id(db, tenant, role) if isinstance(role, str) else role
    assert scopes.keys() <= set(DIMENSIONS)
    with db.admin() as conn:
        row = conn.execute(
            "INSERT INTO core.role_assignment (tenant_id, membership_id, role_id, valid_from, valid_to, granted_by)"
            " VALUES (%s, %s, %s, coalesce(%s, now()), %s, %s) RETURNING id",
            (tenant.id, membership_id, role, valid_from, valid_to, tenant.owner.user_id),
        ).fetchone()
        assert row is not None
        for dimension, ids in scopes.items():
            for value in ids:
                scope_row(conn, tenant, UUID(str(row[0])), dimension, value)
    assert isinstance(row[0], UUID)
    return row[0]


def take_back(db: Database, assignment_id: UUID) -> None:
    """نقش همین حالا گرفته می‌شود، از اتصالی جز اتصال برنامه."""
    sql = "UPDATE core.role_assignment SET revoked_at = now(), revoked_by = granted_by WHERE id = %s"
    with db.admin() as conn:
        assert conn.execute(sql, (assignment_id,)).rowcount == 1


def scope_row(conn: Any, tenant: SeedTenant, assignment_id: UUID, dimension: str, value: UUID) -> None:
    sql = (
        f"INSERT INTO core.role_assignment_scope (tenant_id, assignment_id, dimension, {dimension}_id)"
        " VALUES (%s, %s, %s, %s)"
    )
    conn.execute(sql, (tenant.id, assignment_id, dimension, value))


def membership_of(db: Database, tenant: SeedTenant, user_id: UUID) -> UUID:
    with db.admin() as conn:
        row = conn.execute(
            "SELECT id FROM core.tenant_membership WHERE tenant_id = %s AND user_id = %s", (tenant.id, user_id)
        ).fetchone()
    assert row is not None
    assert isinstance(row[0], UUID)
    return row[0]


type Limits = Mapping[str, Collection[UUID]]


class StandingRole:
    """نقشی واقعی که هر عضو عادی کسب‌وکارهای این آزمون دارد (fixture به نام `members_can`). مالک نقش «همهٔ مجوزها» را دارد
    و این‌جا چیزی نمی‌گیرد."""

    def __init__(self, db: Database, tenants: Collection[SeedTenant]) -> None:
        self._db = db
        self._tenants = tuple(tenants)
        self._roles: dict[UUID, list[tuple[UUID, Limits]]] = {}

    def __call__(self, permissions: Collection[str], *, scopes: Limits | None = None) -> None:
        """جای نقش پیشین را می‌گیرد. `scopes` مثل `{"company_id": [...]}`."""
        self._replace([(permissions, scopes or {})])

    def within(self, grants: Mapping[str, UUID | None]) -> None:
        """هر مجوز در یک نقش جدا: در یک شرکت، یا با `None` همه‌جا؛ مثل «خواندن در شرکت الف» و «خروجی همه‌جا»."""
        self._replace([([code], {} if at is None else {"company_id": [at]}) for code, at in grants.items()])

    def give(self, tenant: SeedTenant, membership_id: UUID) -> None:
        for role, limits in self._roles.get(tenant.id, ()):
            assignment = assign(self._db, tenant, membership_id, role)
            with self._db.admin() as conn:
                conn.execute("SET session_replication_role = replica")  # شناسهٔ دامنه در آزمون‌ها گاهی ساختگی است
                for name, ids in limits.items():
                    for value in ids:
                        scope_row(conn, tenant, assignment, name.removesuffix("_id"), value)

    def _replace(self, grants: Collection[tuple[Collection[str], Limits]]) -> None:
        for tenant in self._tenants:
            gone = [role for role, _ in self._roles.get(tenant.id, ())]
            with self._db.admin() as conn:
                conn.execute("SET session_replication_role = replica")
                conn.execute("DELETE FROM core.role_assignment WHERE role_id = ANY(%s)", (gone,))
                members = conn.execute(
                    "SELECT id FROM core.tenant_membership WHERE tenant_id = %s AND status = 'active' AND NOT is_owner"
                    " AND user_id IN (SELECT id FROM core.app_user WHERE kind = 'human')",
                    (tenant.id,),
                ).fetchall()
            self._roles[tenant.id] = [(new_role(self._db, tenant, *codes), limits) for codes, limits in grants]
            for (membership_id,) in members:
                self.give(tenant, UUID(str(membership_id)))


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

    async def holds(self, uow: UnitOfWork, permission: str, scope: ScopeRef | None = None) -> bool:
        return permission in self.permissions and (scope is None or self.filter.allows(scope))
