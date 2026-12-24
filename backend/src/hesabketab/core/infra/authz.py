"""خواندن مجوز مؤثر از پایگاه داده، کش مجموعهٔ مجوز نقش‌ها و شرط دامنه روی فهرست (۰۲ §۵.۳، ADR 0016).

انتساب‌ها، دامنه‌ها و وضعیت عضو در هر تراکنش یک بار خوانده می‌شوند و هرگز کهنه نیستند. فقط فهرست بلند مجوزهای یک نقش در
حافظهٔ فرایند می‌ماند، با کلید `(مستأجر، نقش، row_version نقش)`: هر تغییر مجوز، نسخهٔ نقش را بالا می‌برد، پس فرایند دیگر
هم در درخواست بعدی فهرست تازه را می‌خواند.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, and_, false, func, or_, select, true

from hesabketab.core.domain.authz import DIMENSIONS, Catalog, FieldGuard, Grant, PermissionDef, Scopes
from hesabketab.core.infra.tables_authz import (
    FIELD_GUARD,
    PERMISSION,
    ROLE,
    ROLE_ASSIGNMENT,
    ROLE_ASSIGNMENT_SCOPE,
    ROLE_PERMISSION,
    ROLE_TEMPLATE_PERMISSION,
)
from hesabketab.core.infra.tables_identity import MEMBERSHIP
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.authorizer import ScopeFilter

__all__ = [
    "AUTHZ_CACHE",
    "CACHE_TTL_S",
    "AuthzCache",
    "ScopeColumns",
    "as_scopes",
    "forget_authz",
    "in_scope",
    "load_catalog",
    "load_grants",
    "open_assignment",
    "scopes_of_assignment",
    "template_permissions",
]

CACHE_TTL_S = 60.0  # تور ایمنی: تغییر دستی role_permission که نسخهٔ نقش را بالا نبرده بیشتر از این پنهان نمی‌ماند
_MAX_ROLES = 5_000
_DIRTY = "hk_authz_changed"
_A, _R, _S, _M = ROLE_ASSIGNMENT.c, ROLE.c, ROLE_ASSIGNMENT_SCOPE.c, MEMBERSHIP.c

type RoleKey = tuple[UUID, UUID, int]


class AuthzCache:
    """کاتالوگ و مجموعهٔ مجوز هر نسخهٔ نقش در حافظهٔ همین فرایند (LRU با سقف و TTL)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._entries: OrderedDict[RoleKey, tuple[frozenset[str], float]] = OrderedDict()
        self._catalog: tuple[Catalog, float] | None = None
        self.generation = 0

    @property
    def catalog(self) -> Catalog | None:
        return self._catalog[0] if self._catalog is not None and self._catalog[1] > self._clock() else None

    @catalog.setter
    def catalog(self, catalog: Catalog) -> None:
        self._catalog = (catalog, self._clock() + CACHE_TTL_S)

    def get(self, key: RoleKey) -> frozenset[str] | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry[1] <= self._clock():
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return entry[0]

    def put(self, key: RoleKey, permissions: frozenset[str], *, generation: int) -> None:
        """`generation` پیش از خواندن پایگاه داده برداشته شده است؛ آنچه در این میان باطل شد نگه داشته نمی‌شود."""
        if generation != self.generation:
            return
        self._entries[key] = (permissions, self._clock() + CACHE_TTL_S)
        self._entries.move_to_end(key)
        if len(self._entries) > _MAX_ROLES:
            self._entries.popitem(last=False)

    def drop(self, tenant_id: UUID, role_ids: Collection[UUID] | None = None) -> None:
        """همهٔ نسخه‌های این نقش‌ها؛ بی `role_ids` همهٔ نقش‌های مستأجر."""
        self.generation += 1
        gone = None if role_ids is None else set(role_ids)
        for key in [k for k in self._entries if k[0] == tenant_id and (gone is None or k[1] in gone)]:
            del self._entries[key]

    def clear(self) -> None:
        """همه‌چیز، با کاتالوگ. برای آزمون‌هایی که پایگاه داده عوض می‌کنند."""
        self.generation += 1
        self._entries.clear()
        self._catalog = None

    def __len__(self) -> int:
        return len(self._entries)


AUTHZ_CACHE = AuthzCache()


def forget_authz(uow: UnitOfWork, role_ids: Collection[UUID] = ()) -> None:
    """این تراکنش نقش یا انتسابی را عوض کرد: از این پس همه‌چیز را از پایگاه داده می‌خواند و چیزی در کش نمی‌گذارد، چون شاید
    برگردد و نسخهٔ دیگری از نقش با همان شماره ساخته شود. پس از COMMIT کش همین فرایند هم پاک می‌شود."""
    uow.session.info[_DIRTY] = True
    if role_ids:
        tenant_id = uow.tenant_id

        async def drop() -> None:
            AUTHZ_CACHE.drop(tenant_id, role_ids)

        uow.run_after_commit(drop)


async def load_catalog(uow: UnitOfWork, *, fresh: bool = False) -> Catalog:
    """مجوزها و محافظ‌های فیلد؛ فقط ارتقا آن‌ها را عوض می‌کند. مجوز کنارگذاشته‌شده میان `permissions` نیست، پس به کسی
    نمی‌رسد. `fresh`: از پایگاه داده، برای دادن دسترسی؛ کش تا یک دقیقه مجوزی را که همین ارتقا آورده نمی‌شناسد."""
    if not fresh and (known := AUTHZ_CACHE.catalog) is not None:
        return known
    g = FIELD_GUARD.c
    permissions = (await uow.session.execute(select(PERMISSION))).mappings().all()
    definitions = {
        row["code"]: PermissionDef(
            code=row["code"],
            module=row["module"],
            title_key=row["description_key"],
            risk=row["risk"],
            scope_dimensions=frozenset(row["scope_dimensions"]),
            allow_service_account=row["allow_service_account"],
            allow_impersonation_write=row["allow_impersonation_write"],
        )
        for row in permissions
        if row["deprecated_at"] is None
    }
    retired = frozenset(row["code"] for row in permissions if row["deprecated_at"] is not None)
    guards: dict[str, tuple[FieldGuard, ...]] = {}
    for row in (await uow.session.execute(select(FIELD_GUARD).order_by(g.resource, g.field))).mappings():
        guard = FieldGuard(**row)
        guards[guard.resource] = (*guards.get(guard.resource, ()), guard)
    AUTHZ_CACHE.catalog = catalog = Catalog(definitions, guards, retired)
    return catalog


def open_assignment(*, planned: bool = False) -> ColumnElement[bool]:
    """انتسابی که همین لحظه (زمان آغاز تراکنش) اعتبار دارد. `planned` انتساب‌های آینده را هم می‌شمارد."""
    clauses = [_A.revoked_at.is_(None), or_(_A.valid_to.is_(None), _A.valid_to > func.now())]
    if not planned:
        clauses.append(_A.valid_from <= func.now())
    return and_(*clauses)


def scopes_of_assignment() -> ColumnElement[Any]:
    """`[[بُعد، شناسه]، …]` همهٔ دامنه‌های ردیف `role_assignment` همان پرس‌وجو."""
    value = func.coalesce(*(_S[f"{d}_id"] for d in DIMENSIONS))
    return (
        select(func.jsonb_agg(func.jsonb_build_array(_S.dimension, value)))
        .where(_S.tenant_id == _A.tenant_id, _S.assignment_id == _A.id)
        .correlate(ROLE_ASSIGNMENT)
        .scalar_subquery()
    )


def as_scopes(pairs: Iterable[tuple[str, str]] | None) -> Scopes:
    found: dict[str, set[UUID]] = {}
    for dimension, value in pairs or ():
        found.setdefault(dimension, set()).add(UUID(value))
    return {dimension: frozenset(values) for dimension, values in found.items()}


@dataclass(frozen=True, slots=True)
class _Assignment:
    id: UUID
    role_id: UUID
    role_version: int
    grants_all: bool
    valid_to: datetime | None
    scopes: Scopes


async def load_grants(uow: UnitOfWork, user_id: UUID, *, fresh: bool = False) -> tuple[Grant, ...]:
    """انتساب‌های زندهٔ عضو فعال، با مجوزهایشان. `fresh` کش نقش را نادیده می‌گیرد."""
    stmt = (
        select(_A.id, _A.role_id, _A.valid_to, _R.grants_all, _R.row_version, scopes_of_assignment().label("scopes"))
        .select_from(MEMBERSHIP)
        .join(ROLE_ASSIGNMENT, and_(_A.tenant_id == _M.tenant_id, _A.membership_id == _M.id))
        .join(ROLE, and_(_R.tenant_id == _A.tenant_id, _R.id == _A.role_id))
        .where(
            _M.tenant_id == uow.tenant_id,
            _M.user_id == user_id,
            _M.status == "active",
            _R.is_active,
            open_assignment(),
        )
    )
    found = [
        _Assignment(row.id, row.role_id, row.row_version, row.grants_all, row.valid_to, as_scopes(row.scopes))
        for row in await uow.session.execute(stmt)
    ]
    sets = await _role_permissions(uow, {a.role_id: a.role_version for a in found if not a.grants_all}, fresh=fresh)
    return tuple(
        Grant(
            permissions=None if a.grants_all else sets[a.role_id],
            scopes=a.scopes,
            valid_to=a.valid_to,
            assignment_id=a.id,
            role_id=a.role_id,
        )
        for a in found
    )


async def _role_permissions(uow: UnitOfWork, versions: dict[UUID, int], *, fresh: bool) -> dict[UUID, frozenset[str]]:
    dirty = _DIRTY in uow.session.info
    sets: dict[UUID, frozenset[str]] = {}
    if not (fresh or dirty):
        for role_id, version in versions.items():
            cached = AUTHZ_CACHE.get((uow.tenant_id, role_id, version))
            if cached is not None:
                sets[role_id] = cached
    missing = sorted(versions.keys() - sets.keys())
    if not missing:
        return sets
    generation = AUTHZ_CACHE.generation
    p = ROLE_PERMISSION.c
    stmt = (
        select(p.role_id, func.array_agg(p.permission_code).label("codes"))
        .where(p.tenant_id == uow.tenant_id, p.role_id.in_(missing))
        .group_by(p.role_id)
    )
    read = {row.role_id: frozenset(row.codes) for row in await uow.session.execute(stmt)}
    for role_id in missing:
        sets[role_id] = read.get(role_id, frozenset())
        if not dirty:
            AUTHZ_CACHE.put((uow.tenant_id, role_id, versions[role_id]), sets[role_id], generation=generation)
    return sets


async def template_permissions(uow: UnitOfWork, template_code: str) -> frozenset[str]:
    t = ROLE_TEMPLATE_PERMISSION.c
    return frozenset(await uow.session.scalars(select(t.permission_code).where(t.template_code == template_code)))


@dataclass(frozen=True, slots=True, kw_only=True)
class ScopeColumns:
    """ستون هر بُعد در یک فهرست؛ نام‌ها همان فیلدهای `ScopeRef` است. بُعدی که این‌جا نیامده در این فهرست وجود ندارد."""

    company_id: ColumnElement[Any] | None = None
    branch_id: ColumnElement[Any] | None = None
    warehouse_id: ColumnElement[Any] | None = None
    cash_box_id: ColumnElement[Any] | None = None
    pos_terminal_id: ColumnElement[Any] | None = None
    cost_center_id: ColumnElement[Any] | None = None
    project_id: ColumnElement[Any] | None = None


def in_scope(scope: ScopeFilter, columns: ScopeColumns) -> ColumnElement[bool]:
    """همان `ScopeFilter.allows` به شکل شرط SQL.

    بُعدی که انتساب محدود کرده و این جدول ندارد (یا در ردیف خالی است) بیرون از دامنه است (fail-closed).
    """
    if scope.is_unrestricted:
        return true()

    def within(dimension: str, allowed: frozenset[UUID]) -> ColumnElement[bool]:
        column = getattr(columns, dimension)
        return false() if column is None else column.in_(sorted(allowed))

    return or_(false(), *(and_(*(within(d, allowed) for d, allowed in grant.items())) for grant in scope.grants))
