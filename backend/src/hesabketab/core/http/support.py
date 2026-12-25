"""مسیرهای رضایت پشتیبانی و دیدن ورودهای پشتیبان (۰۲ §۶)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import AwareDatetime

from hesabketab.core.api.support import (
    ImpersonationSessionOut,
    SupportAccessService,
    SupportGrantIn,
    SupportGrantOut,
)
from hesabketab.core.domain.support import AccessMode, GranteeKind
from hesabketab.core.infra.tables_support import IMPERSONATION_SESSION, SUPPORT_GRANT
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_support = SupportAccessService()
_G, _S = SUPPORT_GRANT.c, IMPERSONATION_SESSION.c

GRANTS = KeysetQuery(
    SortSpec({"starts_at": _G.starts_at, "expires_at": _G.expires_at}, id=_G.id, default="-starts_at"),
    FilterSpec(
        {
            "grantee_kind": choice(_G.grantee_kind, GranteeKind),
            "access_mode": choice(_G.access_mode, AccessMode),
            "expires_at": ranged(_G.expires_at, AwareDatetime),
        }
    ),
)
SESSIONS = KeysetQuery(
    SortSpec({"started_at": _S.started_at}, id=_S.id, default="-started_at"),
    FilterSpec(
        {
            "grant_id": choice(_S.grant_id, UUID),
            "staff_id": choice(_S.staff_id, UUID),
            "mode": choice(_S.mode, AccessMode),
            "started_at": ranged(_S.started_at, AwareDatetime),
        }
    ),
)


@router.get("/core/support-access-grants", operation_id="core_support_access_list")
@hk_route(permission="core.support_access.grant", tx=TxMode.READ)
async def list_grants(uow: Uow, req: Annotated[ListRequest, Depends(GRANTS.request)]) -> Page[SupportGrantOut]:
    """Consents for the support team, past ones included."""
    return await GRANTS.page(uow, _support.grants(uow), req, SupportGrantOut.from_row)


@router.post(
    "/core/support-access-grants", operation_id="core_support_access_grant", status_code=status.HTTP_201_CREATED
)
@hk_route(permission="core.support_access.grant", tx=TxMode.WRITE)
async def grant_access(uow: Uow, body: SupportGrantIn) -> SupportGrantOut:
    """Let the support team enter this workspace for a limited time. A consent starts now, cannot be extended and
    never lets anybody take data out."""
    return await _support.grant(uow, body)


@router.post("/core/support-access-grants/{id}/revoke", operation_id="core_support_access_revoke")
@hk_route(permission="core.support_access.grant", tx=TxMode.WRITE)
async def revoke_access(uow: Uow, id: UUID) -> SupportGrantOut:
    """Take the consent back. Open support sessions end at once."""
    return await _support.revoke(uow, id)


@router.get("/core/impersonation-sessions", operation_id="core_impersonation_list")
@hk_route(permission="core.impersonation.read", tx=TxMode.READ)
async def list_sessions(
    uow: Uow, req: Annotated[ListRequest, Depends(SESSIONS.request)]
) -> Page[ImpersonationSessionOut]:
    """Who of the support team entered this workspace, why and until when."""
    return await SESSIONS.page(uow, _support.sessions(uow), req, ImpersonationSessionOut.from_row)
