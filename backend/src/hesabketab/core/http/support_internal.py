"""مسیرهای داخلی ورود پشتیبانی (۰۲ §۶، ADR 0018).

فقط در `hk serve --internal` هست، که بی `HK_SUPPORT_ACCESS_ENABLED=true` بالا نمی‌آید و فقط گواهی TLS صفحهٔ کنترل را
می‌پذیرد. مستأجر از میزبان درخواست می‌آید و ادعای امضاشده باید همان مستأجر را نام ببرد.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from pydantic import Field

from hesabketab.contracts.dto import Dto
from hesabketab.core.api.support import SupportAccessService, SupportSessionStarted
from hesabketab.core.domain.support import EndReason
from hesabketab.core.infra.support_assertion import MAX_ASSERTION, SupportAssertions
from hesabketab.core.infra.tenancy_routing import routing_lifespan
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.route import Idem, Uow, hk_route

__all__ = ["internal_router"]

internal_router = APIRouter(tags=["core"], lifespan=routing_lifespan)


class ImpersonationStartIn(Dto):
    assertion: str = Field(repr=False, max_length=MAX_ASSERTION)


def _service(request: Request) -> SupportAccessService:
    return SupportAccessService(SupportAssertions.from_settings(request.app.state.hk_settings))


@internal_router.post(
    "/impersonation-sessions", operation_id="core_impersonation_start", status_code=status.HTTP_201_CREATED
)
@hk_route(
    permission=None,
    public=True,
    tx=TxMode.WRITE,
    idempotency=Idem.NONE,
    allow_in_read_only_tenant=True,
    returns_secret=True,
)
async def start_session(
    uow: Uow, body: ImpersonationStartIn, support: Annotated[SupportAccessService, Depends(_service)]
) -> SupportSessionStarted:
    """Open a support session with a signed one-time assertion of the control plane."""
    return await support.start_session(uow, body.assertion)


@internal_router.post(
    "/impersonation-sessions/{id}/end",
    operation_id="core_impersonation_end",
    status_code=status.HTTP_204_NO_CONTENT,
)
@hk_route(permission=None, public=True, tx=TxMode.WRITE, idempotency=Idem.NONE)
async def end_session(uow: Uow, id: UUID) -> None:
    """The staff member has finished. Ending a session twice changes nothing."""
    await SupportAccessService().end_session(uow, id, EndReason.STAFF_ENDED)
