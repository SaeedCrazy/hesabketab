"""مسیرهای کلید API و حساب سرویس (۰۲ §۶)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import AwareDatetime

from hesabketab.core.api.identity_keys import (
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyOut,
    ApiKeyService,
    ServiceAccountCreate,
    ServiceAccountOut,
)
from hesabketab.core.infra.tables_identity import API_KEY
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_keys = ApiKeyService()

KEYS = KeysetQuery(
    SortSpec(
        {"created_at": API_KEY.c.created_at, "expires_at": API_KEY.c.expires_at},
        id=API_KEY.c.id,
        default="-created_at",
    ),
    FilterSpec(
        {
            "user_id": choice(API_KEY.c.user_id, UUID),
            "expires_at": ranged(API_KEY.c.expires_at, AwareDatetime),
            "revoked_at": ranged(API_KEY.c.revoked_at, AwareDatetime, nullable=True),
        }
    ),
)


@router.get("/core/api-keys", operation_id="core_api_key_list")
@hk_route(permission="core.api_key.manage", tx=TxMode.READ)
async def list_api_keys(uow: Uow, req: Annotated[ListRequest, Depends(KEYS.request)]) -> Page[ApiKeyOut]:
    """Keys of this workspace without their secret part."""
    return await KEYS.page(uow, _keys.listing(), req, ApiKeyOut.from_row)


@router.post("/core/api-keys", operation_id="core_api_key_create", status_code=status.HTTP_201_CREATED)
@hk_route(
    permission="core.api_key.manage",
    tx=TxMode.WRITE,
    idempotency=Idem.REQUIRED,
    returns_secret=True,
    replay_fields=set(ApiKeyOut.model_fields),
)
async def create_api_key(uow: Uow, body: ApiKeyCreate) -> ApiKeyCreated:
    """A key for yourself or for a service account. The key is shown once. Needs a fresh second factor."""
    return await _keys.create(uow, body)


@router.post("/core/api-keys/{id}/revoke", operation_id="core_api_key_revoke")
@hk_route(permission="core.api_key.manage", tx=TxMode.WRITE)
async def revoke_api_key(uow: Uow, id: UUID) -> ApiKeyOut:
    """End a key. This cannot be undone. Needs a fresh second factor."""
    return await _keys.revoke(uow, id)


@router.post("/core/service-accounts", operation_id="core_service_account_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission="core.api_key.manage", tx=TxMode.WRITE)
async def create_service_account(uow: Uow, body: ServiceAccountCreate) -> ServiceAccountOut:
    """A member without a login that works only through API keys. Needs a fresh second factor."""
    return await _keys.create_service_account(uow, body)
