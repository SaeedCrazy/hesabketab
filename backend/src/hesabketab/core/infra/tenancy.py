"""دسترسی به دادهٔ چرخهٔ عمر مستأجر: ساخت، حالت مطلوب، حق استفاده، شرکت و شعبه."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import LargeBinary, RowMapping, Text, Uuid, null, select, text, update

from hesabketab.core.domain.tenancy import Entitlement, ProvisionStatus, StepState
from hesabketab.core.infra.tables_tenancy import ENTITLEMENT, PROVISIONING, STATE_DOCUMENT, TENANT
from hesabketab.kernel.context import TenantRef, TenantStatus
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.fn import DbFn, call_one
from hesabketab.kernel.db.uow import UnitOfWork

__all__ = [
    "APPLY_DESIRED_STATE",
    "PROVISION_TENANT",
    "EntitlementRepository",
    "ProvisionRow",
    "ProvisionedTenant",
    "ProvisioningRepository",
    "StateRepository",
    "StoredState",
    "find_tenant",
]


@dataclass(frozen=True, slots=True)
class ProvisionedTenant:
    """نتیجهٔ `core.provision_tenant`."""

    tenant_id: UUID
    owner_user_id: UUID
    company_id: UUID
    created: bool


PROVISION_TENANT = DbFn(
    "core.provision_tenant",
    {
        "p_command_id": Uuid(),
        "p_slug": Text(),
        "p_display_name": Text(),
        "p_owner_mobile": Text(),
        "p_owner_name": Text(),
        "p_company_code": Text(),
        "p_company_name": Text(),
        "p_locale": Text(),
        "p_timezone": Text(),
        "p_deployment": Text(),
    },
    returns=ProvisionedTenant,
)
APPLY_DESIRED_STATE = DbFn(
    "core.apply_desired_state",
    {"p_document": Text(), "p_signature": LargeBinary(), "p_kid": Text()},
    returns=str,
)

# دو فرمان هم‌زمان برای یک مستأجر پشت سر هم می‌شوند؛ دو مستأجر تازه با یک شمارهٔ مالک هم، تا دومی همان کاربر را ببیند
_PROVISION_LOCK = text("SELECT pg_advisory_xact_lock(hashtextextended('core.provision:' || CAST(:what AS text), 0))")

_T, _P, _S, _E = TENANT.c, PROVISIONING.c, STATE_DOCUMENT.c, ENTITLEMENT.c


async def find_tenant(router: DbRouter, slug: str) -> TenantRef | None:
    """مستأجر یک نام میزبان، برای فرمان‌هایی که خارج از یک درخواست HTTP اجرا می‌شوند؛ با نقش `hk_dispatcher`."""
    async with router.dispatcher.connect() as conn:
        row = (await conn.execute(select(_T.id, _T.slug, _T.status).where(_T.slug == slug))).one_or_none()
    return None if row is None else TenantRef(row.id, row.slug, router.cell_id, TenantStatus(row.status))


@dataclass(frozen=True, slots=True)
class ProvisionRow:
    command_id: UUID
    status: ProvisionStatus
    steps: Mapping[str, str]
    owner_user_id: UUID
    company_id: UUID
    error: Mapping[str, Any] | None
    updated_at: datetime

    def done(self, module: str) -> bool:
        return self.steps.get(module) == StepState.DONE


class ProvisioningRepository:
    async def serialize(self, uow: UnitOfWork, owner_mobile: str) -> None:
        for what in (str(uow.tenant_id), owner_mobile):
            await uow.session.execute(_PROVISION_LOCK, {"what": what})

    async def create(self, uow: UnitOfWork, **arguments: object) -> ProvisionedTenant:
        return await call_one(uow, PROVISION_TENANT, **arguments)

    async def read(self, uow: UnitOfWork, *, lock: bool = False) -> ProvisionRow | None:
        stmt = select(*(_P[name] for name in ProvisionRow.__dataclass_fields__)).where(_P.tenant_id == uow.tenant_id)
        if lock:
            stmt = stmt.with_for_update()
        row = (await uow.session.execute(stmt)).mappings().one_or_none()
        if row is None:
            return None
        return ProvisionRow(**(dict(row) | {"status": ProvisionStatus(row["status"])}))

    async def advance(
        self,
        uow: UnitOfWork,
        status: ProvisionStatus,
        *,
        steps: Mapping[str, str] | None = None,
        error: Mapping[str, Any] | None = None,
    ) -> None:
        values: dict[str, Any] = {"status": status.value, "error": null() if error is None else dict(error)}
        if steps is not None:
            values["steps"] = dict(steps)
        await uow.session.execute(update(PROVISIONING).where(_P.tenant_id == uow.tenant_id).values(values))


@dataclass(frozen=True, slots=True)
class StoredState:
    version: int
    document: str
    doc_sha256: bytes


class StateRepository:
    async def lock_tenant(self, uow: UnitOfWork) -> RowMapping | None:
        """دو سند هم‌زمان پشت سر هم می‌شوند و دومی نسخهٔ اعمال‌شدهٔ اولی را می‌بیند. خود ردیف حالت مطلوب برای `hk_app` فقط
        خواندنی است و بار اول وجود ندارد، پس قفل روی ردیف مستأجر است."""
        stmt = select(TENANT).where(_T.id == uow.tenant_id).with_for_update(key_share=True)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def current(self, uow: UnitOfWork) -> StoredState | None:
        stmt = select(_S.version, _S.document, _S.doc_sha256).where(_S.tenant_id == uow.tenant_id)
        row = (await uow.session.execute(stmt)).one_or_none()
        return None if row is None else StoredState(row.version, row.document, bytes(row.doc_sha256))

    async def apply(self, uow: UnitOfWork, document: str, signature: bytes, kid: str) -> str:
        return await call_one(uow, APPLY_DESIRED_STATE, p_document=document, p_signature=signature, p_kid=kid)


class EntitlementRepository:
    async def all(self, uow: UnitOfWork) -> dict[str, Entitlement]:
        stmt = select(_E.feature_key, _E.enabled, _E.limit_value, _E.enforcement).where(_E.tenant_id == uow.tenant_id)
        return {
            row.feature_key: Entitlement(row.enabled, row.limit_value, row.enforcement == "hard")
            for row in await uow.session.execute(stmt)
        }
