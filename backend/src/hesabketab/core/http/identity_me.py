"""مسیرهای `/me` (۰۲ §۶): کاربر فقط حساب خودش را می‌بیند. زمینهٔ تراکنش بی مستأجر است، پس سرویس آن را باز می‌کند."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import AwareDatetime
from sqlalchemy import Select

from hesabketab.core.api.identity_auth_dto import AuthCall
from hesabketab.core.api.identity_auth_steps import own_session, own_user
from hesabketab.core.api.identity_me import (
    MeOut,
    MePatch,
    MeService,
    MySession,
    MyTenant,
    SecurityEvent,
    SecurityEventOut,
)
from hesabketab.core.http.identity_auth import Call
from hesabketab.core.infra.tables_identity import AUTH_EVENT, HOST_TENANT, USER_SESSION
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_me = MeService()

TENANTS = KeysetQuery(
    SortSpec({"display_name": HOST_TENANT.c.display_name}, id=HOST_TENANT.c.id, default="display_name"),
    FilterSpec({"status": choice(HOST_TENANT.c.status, str)}),
)
SESSIONS = KeysetQuery(
    SortSpec({"last_seen_at": USER_SESSION.c.last_seen_at}, id=USER_SESSION.c.id, default="-last_seen_at"),
    FilterSpec({"client_kind": choice(USER_SESSION.c.client_kind, str)}),
)
EVENTS = KeysetQuery(
    SortSpec({"occurred_at": AUTH_EVENT.c.occurred_at}, id=AUTH_EVENT.c.id, default="-occurred_at"),
    FilterSpec(
        {
            "event": choice(AUTH_EVENT.c.event, SecurityEvent),
            "occurred_at": ranged(AUTH_EVENT.c.occurred_at, AwareDatetime),
        }
    ),
)


async def _page[T](
    call: AuthCall, query: KeysetQuery, stmt: Callable[[UUID], Select[Any]], req: ListRequest, item: Any
) -> Page[T]:
    user_id = own_user(call)
    async with unit_of_work(call.as_user(user_id), TxMode.READ) as uow:
        await own_session(uow, call, personal=True)
        return await query.page(uow, stmt(user_id), req, item)


@router.get("/me", operation_id="core_me_get")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def get_me(call: Call) -> MeOut:
    """You, this workspace and the state of your session. It also answers while a second factor is pending. A
    point-of-sale PIN session and an API key get only the name, the workspace and the session."""
    return await _me.get(call)


@router.patch("/me", operation_id="core_me_update")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def update_me(call: Call, body: MePatch, expected_version: IfMatch) -> MeOut:
    """Change your display name or language. It holds in every workspace you belong to."""
    return await _me.update(call, body, expected_version=expected_version)


@router.get("/me/tenants", operation_id="core_me_tenant_list")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def list_my_tenants(call: Call, req: Annotated[ListRequest, Depends(TENANTS.request)]) -> Page[MyTenant]:
    """Workspaces you are an active member of; `/auth/switch-tenant` takes you to one."""
    return await _page(call, TENANTS, _me.tenants, req, MyTenant.from_row)


@router.get("/me/sessions", operation_id="core_me_session_list")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def list_my_sessions(call: Call, req: Annotated[ListRequest, Depends(SESSIONS.request)]) -> Page[MySession]:
    """Your open sessions in every workspace."""
    current = call.ctx.session_id
    return await _page(call, SESSIONS, _me.sessions, req, lambda row: MySession(**row, current=row["id"] == current))


@router.delete("/me/sessions/{id}", operation_id="core_me_session_delete", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def end_my_session(call: Call, id: UUID) -> None:
    """End one of your sessions, for example on a phone you no longer have."""
    await _me.end_other(call, id)


@router.get("/me/security-events", operation_id="core_me_security_event_list")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def list_my_security_events(
    call: Call, req: Annotated[ListRequest, Depends(EVENTS.request)]
) -> Page[SecurityEventOut]:
    """Sign-ins, failures, password changes and ended sessions of your account."""
    return await _page(call, EVENTS, _me.security_events, req, SecurityEventOut)
