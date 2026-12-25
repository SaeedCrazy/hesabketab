"""مسیرهای اعضا (۰۲ §۶). انتساب نقش و مجوز مؤثر در ناحیهٔ مجوز است (S06)."""

from __future__ import annotations

from functools import partial
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status

from hesabketab.core.api.identity_auth import AuthService
from hesabketab.core.api.identity_auth_dto import InvitationAccept, InvitationAccepted
from hesabketab.core.api.identity_devices import DeviceService, PinSet
from hesabketab.core.api.identity_members import (
    InvitationOut,
    InviteMember,
    MemberOut,
    MemberPatch,
    MemberService,
    MembershipStatus,
)
from hesabketab.core.http.identity_auth import Call
from hesabketab.core.http.identity_cookies import deliver
from hesabketab.core.infra.identity_runtime import Charges
from hesabketab.core.infra.tables_identity import MEMBERSHIP
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_members = MemberService()
_devices = DeviceService()
_auth = AuthService()

# نام و شماره فیلتر یا مرتب‌سازی نمی‌شود: با آن کاربری که شماره‌ها را پوشیده می‌بیند رقم به رقم پیدایشان می‌کرد
MEMBERS = KeysetQuery(
    SortSpec({"created_at": MEMBERSHIP.c.created_at}, id=MEMBERSHIP.c.id, default="created_at"),
    FilterSpec(
        {
            "status": choice(MEMBERSHIP.c.status, MembershipStatus),
            "is_owner": choice(MEMBERSHIP.c.is_owner, bool),
        }
    ),
)


@router.get("/core/members", operation_id="core_member_list")
@hk_route(permission="core.member.read", tx=TxMode.READ)
async def list_members(uow: Uow, req: Annotated[ListRequest, Depends(MEMBERS.request)]) -> Page[MemberOut]:
    """Members, invited people and service accounts. Phone and e-mail are masked without `core.member.contact.read`."""
    item = partial(MemberOut.from_row, with_contact=await _members.may_read_contact(uow))
    return await MEMBERS.page(uow, _members.list_members(uow), req, item)


@router.post(
    "/core/members/invitations", operation_id="core_member_invitation_create", status_code=status.HTTP_201_CREATED
)
@hk_route(permission="core.member.invite", tx=TxMode.WRITE)
async def invite_member(uow: Uow, body: InviteMember, charges: Annotated[Charges, Depends(Charges)]) -> InvitationOut:
    """Invite a person by mobile number. The link goes out by SMS and works for seven days; a new invitation ends the
    earlier one. An active or suspended member answers 409. With `role_ids` it also needs a second factor of the last
    15 minutes. A workspace sends at most 30 invitations an hour."""
    return await _members.invitation(uow, await _members.invite(uow, body, charges))


@router.post("/core/members/invitations/{id}/accept", operation_id="core_member_invitation_accept")
@hk_route(permission=None, tx=TxMode.READ, personal=True)
async def accept_invitation(call: Call, id: UUID, body: InvitationAccept, response: Response) -> InvitationAccepted:
    """Join the workspace. First prove the invited number: `/auth/otp/request` with purpose `invitation`, then
    `/auth/otp/verify`. An account that an invitation created also gives its own name here. Your earlier sessions in
    this workspace end."""
    result = await _auth.accept_invitation(id, body, call)
    return result.model_copy(update={"session": deliver(result.session, response)})


@router.patch("/core/members/{id}", operation_id="core_member_update")
@hk_route(permission="core.member.manage", tx=TxMode.WRITE)
async def update_member(uow: Uow, id: UUID, body: MemberPatch, expected_version: IfMatch) -> MemberOut:
    """Suspend, reactivate or remove a member, or change who owns the workspace. Needs a second factor of the last
    15 minutes. The last active owner cannot leave, and a suspended or removed owner stops being an owner."""
    match body.status or body.ownership:
        case "suspended":
            change = _members.suspend
        case "active":
            change = _members.reactivate
        case "removed":
            change = _members.remove
        case "grant":
            change = _members.grant_ownership
        case "revoke":
            change = _members.revoke_ownership
        case _:
            change = _members.transfer_ownership
    await change(uow, id, expected_version=expected_version)
    return await _members.get(uow, id)


@router.put("/core/members/{id}/pin", operation_id="core_member_pin_set", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission=None, tx=TxMode.READ, idempotency=Idem.NONE)
async def set_member_pin(call: Call, id: UUID, body: PinSet) -> None:
    """Set the point-of-sale PIN: your own, or another member's with `core.member.manage` and a fresh second factor.
    It also unlocks a locked PIN."""
    await _devices.set_member_pin(call.ctx, id, body.pin.get_secret_value())
