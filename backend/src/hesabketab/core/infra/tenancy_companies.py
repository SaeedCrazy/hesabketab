"""شرکت و شعبه در پایگاه داده، و آنچه گام‌های راه‌اندازی از آن‌ها می‌پرسند."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import RowMapping, exists, func, insert, not_, or_, select

from hesabketab.core.infra.tables_identity import MEMBERSHIP
from hesabketab.core.infra.tables_tenancy import BRANCH, COMPANY, TENANT
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = [
    "active_branches",
    "active_companies",
    "find_branch",
    "find_company",
    "has_colleague",
    "has_company_identity",
    "insert_branch",
    "insert_company",
    "known_company",
    "lock_companies",
]

_C, _B, _M = COMPANY.c, BRANCH.c, MEMBERSHIP.c


async def lock_companies(uow: UnitOfWork) -> None:
    """بستن شرکت و شعبه پشت سر هم می‌شود؛ وگرنه دو بستن هم‌زمان هر کدام دیگری را فعال می‌دید و هیچ‌کدام نمی‌ماند."""
    stmt = select(TENANT.c.id).where(TENANT.c.id == uow.tenant_id)
    await uow.session.execute(stmt.with_for_update(key_share=True))


async def insert_company(uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping:
    stmt = insert(COMPANY).values(tenant_id=uow.tenant_id, **values).returning(*_C)
    return (await uow.session.execute(stmt)).mappings().one()


async def insert_branch(uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping:
    stmt = insert(BRANCH).values(tenant_id=uow.tenant_id, **values).returning(*_B)
    return (await uow.session.execute(stmt)).mappings().one()


async def find_company(uow: UnitOfWork, company_id: UUID) -> RowMapping | None:
    return (await uow.session.execute(select(COMPANY).where(_C.id == company_id))).mappings().one_or_none()


async def find_branch(uow: UnitOfWork, branch_id: UUID) -> RowMapping | None:
    return (await uow.session.execute(select(BRANCH).where(_B.id == branch_id))).mappings().one_or_none()


async def known_company(uow: UnitOfWork, company_id: UUID) -> bool:
    return await uow.session.scalar(select(_C.id).where(_C.id == company_id)) is not None


async def active_companies(uow: UnitOfWork) -> int:
    """شرکت‌های واقعی فعال؛ شرکت آزمایشی انتقال داده جای هیچ‌کدام را نمی‌گیرد."""
    return await uow.session.scalar(select(func.count()).where(_C.is_active, _C.kind == "live")) or 0


async def active_branches(uow: UnitOfWork, company_id: UUID) -> int:
    return await uow.session.scalar(select(func.count()).where(_B.is_active, _B.company_id == company_id)) or 0


async def has_company_identity(uow: UnitOfWork) -> bool:
    missing = or_(_C.legal_name.is_(None), _C.national_id.is_(None), _C.economic_code.is_(None))
    incomplete = exists(select(_C.id).where(_C.is_active, _C.kind == "live", missing))
    return bool(await uow.session.scalar(select(not_(incomplete))))


async def has_colleague(uow: UnitOfWork) -> bool:
    stmt = select(exists(select(_M.id).where(_M.is_owner.is_(False), _M.status.in_(("active", "invited")))))
    return bool(await uow.session.scalar(stmt))
