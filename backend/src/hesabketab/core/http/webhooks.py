"""مسیرهای webhook (۰۲ §۶). هر نوشتن عامل دوم تازه می‌خواهد: مقصد تازه یعنی راه تازه‌ای برای بیرون رفتن داده."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from pydantic import AwareDatetime

from hesabketab.core.api.webhooks import (
    MANAGE,
    READ,
    WebhookDeliveryOut,
    WebhookEndpointCreated,
    WebhookEndpointIn,
    WebhookEndpointOut,
    WebhookEndpointPatch,
    WebhookService,
)
from hesabketab.core.infra.tables_webhooks import SENT_EVENT, WEBHOOK_DELIVERY, WEBHOOK_ENDPOINT
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_webhooks = WebhookService()
_E, _D = WEBHOOK_ENDPOINT.c, WEBHOOK_DELIVERY.c

ENDPOINTS = KeysetQuery(
    SortSpec({"created_at": _E.created_at}, id=_E.id, default="-created_at"),
    FilterSpec({"status": choice(_E.status, str)}),
)
DELIVERIES = KeysetQuery(
    SortSpec({"created_at": _D.created_at}, id=_D.id, default="-created_at"),
    FilterSpec(
        {
            "endpoint_id": choice(_D.endpoint_id, UUID),
            "status": choice(_D.status, str),
            "event_type": choice(SENT_EVENT.c.event_type, str),
            "created_at": ranged(_D.created_at, AwareDatetime),
        }
    ),
)


@router.get("/core/webhooks/endpoints", operation_id="core_webhook_endpoint_list")
@hk_route(permission=READ, tx=TxMode.READ)
async def list_endpoints(uow: Uow, req: Annotated[ListRequest, Depends(ENDPOINTS.request)]) -> Page[WebhookEndpointOut]:
    """Addresses that receive the events of this business. Their secrets are never shown again."""
    return await ENDPOINTS.page(uow, await _webhooks.endpoints(uow), req, await _webhooks.shown(uow))


@router.post(
    "/core/webhooks/endpoints", operation_id="core_webhook_endpoint_create", status_code=status.HTTP_201_CREATED
)
@hk_route(
    permission=MANAGE,
    tx=TxMode.WRITE,
    idempotency=Idem.REQUIRED,
    returns_secret=True,
    replay_fields=set(WebhookEndpointOut.model_fields),
)
async def create_endpoint(uow: Uow, body: WebhookEndpointIn) -> WebhookEndpointCreated:
    """Send events to this address, signed as in the Standard Webhooks specification. The secret is shown once.

    Only a 2xx answer within 10 seconds is a success; other answers are tried again for seven days. A message can arrive
    more than once, so compare `webhook-id`. Needs a fresh second factor."""
    return await _webhooks.create_endpoint(uow, body)


@router.get("/core/webhooks/endpoints/{id}", operation_id="core_webhook_endpoint_get")
@hk_route(permission=READ, tx=TxMode.READ)
async def get_endpoint(uow: Uow, id: UUID) -> WebhookEndpointOut:
    """One address and its health."""
    return await _webhooks.get(uow, id)


@router.patch("/core/webhooks/endpoints/{id}", operation_id="core_webhook_endpoint_update")
@hk_route(permission=MANAGE, tx=TxMode.WRITE)
async def update_endpoint(
    uow: Uow, id: UUID, body: WebhookEndpointPatch, expected_version: IfMatch
) -> WebhookEndpointOut:
    """Change, pause or turn on an address. Only the fields you send change. Needs a fresh second factor."""
    return await _webhooks.update(uow, id, body, expected_version)


@router.delete(
    "/core/webhooks/endpoints/{id}",
    operation_id="core_webhook_endpoint_delete",
    status_code=status.HTTP_204_NO_CONTENT,
)
@hk_route(permission=MANAGE, tx=TxMode.WRITE)
async def delete_endpoint(uow: Uow, id: UUID, expected_version: IfMatch) -> None:
    """Remove an address for good: waiting messages are dropped and its secret is erased. Needs a fresh second
    factor."""
    await _webhooks.remove(uow, id, expected_version)


@router.post("/core/webhooks/endpoints/{id}/rotate-secret", operation_id="core_webhook_endpoint_rotate_secret")
@hk_route(
    permission=MANAGE,
    tx=TxMode.WRITE,
    idempotency=Idem.REQUIRED,
    returns_secret=True,
    replay_fields=set(WebhookEndpointOut.model_fields),
)
async def rotate_secret(uow: Uow, id: UUID) -> WebhookEndpointCreated:
    """A new secret, shown once. For 24 hours messages carry a signature of the previous one too. Needs a fresh second
    factor."""
    return await _webhooks.rotate_secret(uow, id)


@router.post(
    "/core/webhooks/endpoints/{id}/test",
    operation_id="core_webhook_endpoint_test",
    status_code=status.HTTP_202_ACCEPTED,
)
@hk_route(permission=MANAGE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def test_endpoint(uow: Uow, id: UUID) -> WebhookDeliveryOut:
    """Send a test event to this address only. Follow the delivery to see the answer. Needs a fresh second factor."""
    return await _webhooks.test(uow, id)


@router.get("/core/webhooks/deliveries", operation_id="core_webhook_delivery_list")
@hk_route(permission=READ, tx=TxMode.READ)
async def list_deliveries(
    uow: Uow, req: Annotated[ListRequest, Depends(DELIVERIES.request)]
) -> Page[WebhookDeliveryOut]:
    """Messages sent or waiting, newest first."""
    return await DELIVERIES.page(uow, await _webhooks.deliveries(uow), req, WebhookDeliveryOut)


@router.post(
    "/core/webhooks/deliveries/{id}/redeliver",
    operation_id="core_webhook_delivery_redeliver",
    status_code=status.HTTP_202_ACCEPTED,
)
@hk_route(permission=MANAGE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def redeliver(uow: Uow, id: UUID) -> WebhookDeliveryOut:
    """Send a message again now, with the same `webhook-id`. Needs a fresh second factor."""
    return await _webhooks.replay(uow, id)
