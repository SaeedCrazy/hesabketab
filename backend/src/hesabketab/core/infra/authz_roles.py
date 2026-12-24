"""خواندن و نوشتن نقش، انتساب و قاعدهٔ تفکیک وظیفه در زمینهٔ مستأجر."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from itertools import groupby
from operator import attrgetter
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, RowMapping, Select, and_, delete, func, insert, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from hesabketab.core.domain.authz import Grant, Scopes, StaticConflict
from hesabketab.core.domain.identity_policy import MembershipStatus
from hesabketab.core.infra.authz import as_scopes, open_assignment, scopes_of_assignment
from hesabketab.core.infra.tables_authz import (
    BRANCH_OF,
    COMPANY_OF,
    ROLE,
    ROLE_ASSIGNMENT,
    ROLE_ASSIGNMENT_SCOPE,
    ROLE_PERMISSION,
    SOD_RULE,
)
from hesabketab.core.infra.tables_identity import APP_USER, MEMBERSHIP
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError

__all__ = [
    "Assignment",
    "Role",
    "actor_rule",
    "assignment_listing",
    "branch_companies",
    "find_assignment",
    "find_role",
    "find_roles",
    "find_rule",
    "holders_of",
    "insert_assignment",
    "insert_role",
    "insert_rule",
    "is_assigned",
    "known_companies",
    "lock_authz",
    "member_grants",
    "owner_role",
    "revoke_assignments",
    "role_listing",
    "rule_listing",
    "set_role_permissions",
    "static_conflicts",
]

_LOCK_SPACE = 1096042586  # «ATHZ»
_A, _R, _M, _P = ROLE_ASSIGNMENT.c, ROLE.c, MEMBERSHIP.c, ROLE_PERMISSION.c


async def lock_authz(uow: UnitOfWork) -> None:
    """تغییرهای نقش، انتساب و قاعده در یک کسب‌وکار پشت سر هم می‌شوند.

    بی آن، دو درخواست هم‌زمان هر کدام نیمی از یک ترکیب ممنوع را می‌دادند، یا کسی که همین حالا دسترسی‌اش گرفته می‌شود در همان
    لحظه آن را به دیگری می‌بخشید. همیشه نخستین قفل این کارهاست.
    """
    key = func.hashtext(str(uow.tenant_id))
    await uow.session.execute(select(func.pg_advisory_xact_lock(_LOCK_SPACE, key)))


# ---------------------------------------------------------------- نقش


@dataclass(frozen=True, slots=True)
class Role:
    id: UUID
    code: str
    is_system: bool
    grants_all: bool
    is_active: bool
    row_version: int
    permissions: frozenset[str]


def _codes() -> ColumnElement[Any]:
    codes = select(func.array_agg(_P.permission_code)).where(_P.tenant_id == _R.tenant_id, _P.role_id == _R.id)
    return codes.correlate(ROLE).scalar_subquery()


def role_listing(tenant_id: UUID) -> Select[Any]:
    count = select(func.count()).where(_P.tenant_id == _R.tenant_id, _P.role_id == _R.id).correlate(ROLE)
    return select(ROLE, count.scalar_subquery().label("permission_count")).where(_R.tenant_id == tenant_id)


async def find_roles(uow: UnitOfWork, role_ids: Collection[UUID]) -> list[Role]:
    stmt = select(_R.id, _R.code, _R.is_system, _R.grants_all, _R.is_active, _R.row_version, _codes().label("codes"))
    rows = await uow.session.execute(stmt.where(_R.tenant_id == uow.tenant_id, _R.id.in_(role_ids)))
    return [
        Role(
            id=row.id,
            code=row.code,
            is_system=row.is_system,
            grants_all=row.grants_all,
            is_active=row.is_active,
            row_version=row.row_version,
            permissions=frozenset(row.codes or ()),
        )
        for row in rows
    ]


async def find_role(uow: UnitOfWork, role_id: UUID) -> Role:
    found = await find_roles(uow, [role_id])
    if not found:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    return found[0]


async def owner_role(uow: UnitOfWork) -> UUID:
    """نقش آمادهٔ «همهٔ مجوزها». آماده‌سازی مستأجر آن را ساخته است و غیرفعال نمی‌شود."""
    found: UUID | None = await uow.session.scalar(
        select(_R.id).where(_R.tenant_id == uow.tenant_id, _R.code == "owner")
    )
    if found is None:
        raise ProblemError(ErrorCode.INTERNAL_INVARIANT)
    return found


async def insert_role(uow: UnitOfWork, values: Mapping[str, Any]) -> UUID | None:
    """None: این کد را نقش دیگری دارد."""
    stmt = pg_insert(ROLE).values(tenant_id=uow.tenant_id, **values)
    role_id: UUID | None = await uow.session.scalar(
        stmt.on_conflict_do_nothing(index_elements=["tenant_id", "code"]).returning(_R.id)
    )
    return role_id


async def set_role_permissions(
    uow: UnitOfWork, role_id: UUID, *, add: Collection[str], remove: Collection[str]
) -> None:
    if remove:
        gone = delete(ROLE_PERMISSION).where(
            _P.tenant_id == uow.tenant_id, _P.role_id == role_id, _P.permission_code.in_(remove)
        )
        await uow.session.execute(gone)
    if add:
        rows = [{"tenant_id": uow.tenant_id, "role_id": role_id, "permission_code": code} for code in sorted(add)]
        await uow.session.execute(insert(ROLE_PERMISSION).values(rows))


# ---------------------------------------------------------------- انتساب


@dataclass(frozen=True, slots=True)
class Assignment:
    id: UUID
    membership_id: UUID
    user_id: UUID
    is_owner: bool
    role_id: UUID
    valid_to: datetime | None
    revoked: bool
    scopes: Scopes


def assignment_listing(tenant_id: UUID) -> Select[Any]:
    return (
        select(
            _A.id,
            _A.membership_id,
            _A.role_id,
            _R.code.label("role_code"),
            _R.name.label("role_name"),
            _A.valid_from,
            _A.valid_to,
            _A.granted_by,
            _A.revoked_at,
            open_assignment().label("in_force"),
            scopes_of_assignment().label("scopes"),
        )
        .join_from(ROLE_ASSIGNMENT, ROLE, and_(_R.tenant_id == _A.tenant_id, _R.id == _A.role_id))
        .where(_A.tenant_id == tenant_id)
    )


async def find_assignment(uow: UnitOfWork, assignment_id: UUID) -> Assignment:
    stmt = (
        select(
            _A.id,
            _A.membership_id,
            _M.user_id,
            _M.is_owner,
            _A.role_id,
            _A.valid_to,
            _A.revoked_at,
            scopes_of_assignment().label("scopes"),
        )
        .join_from(ROLE_ASSIGNMENT, MEMBERSHIP, and_(_M.tenant_id == _A.tenant_id, _M.id == _A.membership_id))
        .where(_A.tenant_id == uow.tenant_id, _A.id == assignment_id)
    )
    row = (await uow.session.execute(stmt)).one_or_none()
    if row is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    return Assignment(
        id=row.id,
        membership_id=row.membership_id,
        user_id=row.user_id,
        is_owner=row.is_owner,
        role_id=row.role_id,
        valid_to=row.valid_to,
        revoked=row.revoked_at is not None,
        scopes=as_scopes(row.scopes),
    )


async def insert_assignment(
    uow: UnitOfWork,
    membership_id: UUID,
    role_id: UUID,
    scopes: Scopes,
    *,
    granted_by: UUID,
    valid_from: datetime | None = None,
    valid_to: datetime | None = None,
) -> UUID:
    values: dict[str, Any] = {
        "tenant_id": uow.tenant_id,
        "membership_id": membership_id,
        "role_id": role_id,
        "granted_by": granted_by,
        "valid_to": valid_to,
    }
    if valid_from is not None:
        values["valid_from"] = valid_from
    assignment_id: UUID = (
        await uow.session.execute(insert(ROLE_ASSIGNMENT).values(values).returning(_A.id))
    ).scalar_one()
    for dimension, ids in scopes.items():
        rows = [
            {
                "tenant_id": uow.tenant_id,
                "assignment_id": assignment_id,
                "dimension": dimension,
                f"{dimension}_id": value,
            }
            for value in sorted(ids)
        ]
        try:
            async with uow.savepoint():
                await uow.session.execute(insert(ROLE_ASSIGNMENT_SCOPE).values(rows))
        except ProblemError as exc:  # جدول صاحب این بُعد مال ماژول دیگری است؛ فقط کلید خارجی‌اش این‌جا پیداست
            if exc.code is not ErrorCode.REFERENCE_NOT_FOUND:
                raise
            error = FieldError(pointer=f"/scopes/{dimension}_ids", code=ErrorCode.REFERENCE_NOT_FOUND)
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error]) from exc
    return assignment_id


async def is_assigned(
    uow: UnitOfWork,
    membership_id: UUID,
    role_id: UUID,
    scopes: Scopes,
    *,
    valid_from: datetime | None,
    valid_to: datetime | None,
) -> bool:
    """انتساب بازی از همین نقش و درست با همین محدوده هست که همهٔ این مدت را می‌پوشاند.

    «همین حالا» لحظهٔ این دستور است، نه آغاز تراکنش: انتسابی که درخواست هم‌زمان در انتظار قفل ساخت، پس از آغاز این
    تراکنش شروع شده است.
    """
    covers = _A.valid_to.is_(None) if valid_to is None else or_(_A.valid_to.is_(None), _A.valid_to >= valid_to)
    stmt = select(scopes_of_assignment()).where(
        _A.tenant_id == uow.tenant_id,
        _A.membership_id == membership_id,
        _A.role_id == role_id,
        open_assignment(planned=True),
        _A.valid_from <= func.coalesce(valid_from, func.statement_timestamp()),
        covers,
    )
    return any(as_scopes(found) == scopes for found in await uow.session.scalars(stmt))


async def revoke_assignments(uow: UnitOfWork, where: ColumnElement[bool], *, by: UUID) -> list[UUID]:
    stmt = (
        update(ROLE_ASSIGNMENT)
        .where(_A.tenant_id == uow.tenant_id, _A.revoked_at.is_(None), where)
        .values(revoked_at=func.now(), revoked_by=by)
    )
    return list(await uow.session.scalars(stmt.returning(_A.id)))


async def known_companies(uow: UnitOfWork, company_ids: Collection[UUID]) -> set[UUID]:
    c = COMPANY_OF.c
    return set(await uow.session.scalars(select(c.id).where(c.tenant_id == uow.tenant_id, c.id.in_(company_ids))))


async def branch_companies(uow: UnitOfWork, branch_ids: Collection[UUID]) -> dict[UUID, UUID]:
    b = BRANCH_OF.c
    stmt = select(b.id, b.company_id).where(b.tenant_id == uow.tenant_id, b.id.in_(branch_ids))
    return {row.id: row.company_id for row in await uow.session.execute(stmt)}


# ---------------------------------------------------------------- تفکیک وظیفهٔ ایستا


def rule_listing(tenant_id: UUID) -> Select[Any]:
    return select(SOD_RULE).where(SOD_RULE.c.tenant_id == tenant_id)


async def find_rule(uow: UnitOfWork, rule_id: UUID) -> RowMapping:
    row = (
        (await uow.session.execute(rule_listing(uow.tenant_id).where(SOD_RULE.c.id == rule_id)))
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
    return row


async def static_conflicts(uow: UnitOfWork) -> list[StaticConflict]:
    s = SOD_RULE.c
    stmt = select(SOD_RULE).where(s.tenant_id == uow.tenant_id, s.kind == "static_conflict", s.is_active)
    return [
        StaticConflict(
            rule_id=row.id,
            code=row.code,
            name=row.name,
            permission_a=row.permission_a,
            permission_b=row.permission_b,
            company_id=row.company_id,
            blocks=row.enforcement == "block",
            exempt_owner=row.exempt_owner,
        )
        for row in await uow.session.execute(stmt.order_by(s.code))
    ]


@dataclass(frozen=True, slots=True)
class ActorRule:
    id: UUID
    enforcement: str
    exempt_owner: bool
    company_id: UUID | None


async def actor_rule(uow: UnitOfWork, code: str) -> ActorRule | None:
    """قاعدهٔ روشن `distinct_actor` با این کد."""
    s = SOD_RULE.c
    stmt = select(s.id, s.enforcement, s.exempt_owner, s.company_id).where(
        s.tenant_id == uow.tenant_id, s.code == code, s.kind == "distinct_actor", s.is_active
    )
    row = (await uow.session.execute(stmt)).one_or_none()
    return None if row is None else ActorRule(*row)


async def insert_rule(uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping | None:
    """None: این کد را قاعدهٔ دیگری دارد."""
    stmt = pg_insert(SOD_RULE).values(tenant_id=uow.tenant_id, **values)
    stmt = stmt.on_conflict_do_nothing(index_elements=["tenant_id", "code"])
    return (await uow.session.execute(stmt.returning(SOD_RULE))).mappings().one_or_none()


async def holders_of(uow: UnitOfWork, role_id: UUID) -> list[UUID]:
    stmt = select(_A.membership_id).where(
        _A.tenant_id == uow.tenant_id, _A.role_id == role_id, open_assignment(planned=True)
    )
    return list(await uow.session.scalars(stmt.distinct()))


@dataclass(frozen=True, slots=True)
class MemberGrants:
    membership_id: UUID
    user_id: UUID
    is_owner: bool
    is_service: bool
    grants: tuple[Grant, ...]


async def member_grants(
    uow: UnitOfWork, membership_ids: Iterable[UUID] | None = None, *, planned: bool = True
) -> list[MemberGrants]:
    """همهٔ انتساب‌های لغونشده و منقضی‌نشدهٔ عضوها، با انتساب‌های آینده و عضوهای معلق: ترکیب ممنوع پیش از آن که کار بیفتد
    دیده می‌شود. بی `membership_ids` همهٔ عضوهای حذف‌نشده.

    `planned=False`: فقط دسترسی همین لحظهٔ عضوهای فعال."""
    stmt = (
        select(
            _M.id,
            _M.user_id,
            _M.is_owner,
            APP_USER.c.kind,
            _A.id.label("assignment_id"),
            _A.role_id,
            _A.valid_from,
            _A.valid_to,
            _R.grants_all,
            scopes_of_assignment().label("scopes"),
        )
        .select_from(MEMBERSHIP)
        .join(ROLE_ASSIGNMENT, and_(_A.tenant_id == _M.tenant_id, _A.membership_id == _M.id))
        .join(ROLE, and_(_R.tenant_id == _A.tenant_id, _R.id == _A.role_id))
        .outerjoin(APP_USER, APP_USER.c.id == _M.user_id)
        .where(
            _M.tenant_id == uow.tenant_id,
            _M.status != MembershipStatus.REMOVED.value if planned else _M.status == MembershipStatus.ACTIVE.value,
            _R.is_active,
            open_assignment(planned=planned),
        )
        .order_by(_M.id, _A.id)
    )
    if membership_ids is not None:
        stmt = stmt.where(_M.id.in_(list(membership_ids)))
    rows = (await uow.session.execute(stmt)).all()
    sets = {role.id: role.permissions for role in await find_roles(uow, {row.role_id for row in rows})} if rows else {}
    found: list[MemberGrants] = []
    for _, group in groupby(rows, key=attrgetter("id")):
        own = list(group)
        grants = tuple(
            Grant(
                permissions=None if row.grants_all else sets[row.role_id],
                scopes=as_scopes(row.scopes),
                valid_from=row.valid_from,
                valid_to=row.valid_to,
                assignment_id=row.assignment_id,
                role_id=row.role_id,
            )
            for row in own
        )
        first = own[0]
        found.append(MemberGrants(first.id, first.user_id, first.is_owner, first.kind == "service", grants))
    return found
