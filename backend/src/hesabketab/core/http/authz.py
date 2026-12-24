"""مسیرهای مجوز (۰۲ §۶): کاتالوگ مجوز، نقش، انتساب، مجوز مؤثر و تفکیک وظیفه."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status

from hesabketab.core.api.authz_roles import (
    EffectivePermissionsOut,
    PermissionsOut,
    RoleAssignmentCreated,
    RoleAssignmentIn,
    RoleIn,
    RoleOut,
    RolePatch,
    RolePermissionsIn,
    RoleService,
    RoleSummary,
)
from hesabketab.core.api.authz_sod import (
    Enforcement,
    RuleKind,
    SodConflictsOut,
    SodRuleIn,
    SodRuleOut,
    SodRulePatch,
    SodService,
)
from hesabketab.core.infra.tables_authz import ROLE, SOD_RULE
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_roles = RoleService()
_sod = SodService()

ROLES = KeysetQuery(
    SortSpec({"name": ROLE.c.name, "created_at": ROLE.c.created_at}, id=ROLE.c.id, default="name"),
    FilterSpec({"is_system": choice(ROLE.c.is_system, bool), "is_active": choice(ROLE.c.is_active, bool)}),
)
RULES = KeysetQuery(
    SortSpec({"code": SOD_RULE.c.code, "created_at": SOD_RULE.c.created_at}, id=SOD_RULE.c.id, default="code"),
    FilterSpec(
        {
            "kind": choice(SOD_RULE.c.kind, RuleKind),
            "enforcement": choice(SOD_RULE.c.enforcement, Enforcement),
            "is_active": choice(SOD_RULE.c.is_active, bool),
        }
    ),
)


@router.get("/core/permissions", operation_id="core_permission_list")
@hk_route(permission="core.role.read", tx=TxMode.READ)
async def list_permissions(uow: Uow) -> PermissionsOut:
    """Every permission of the product, for the role editor. The list changes only with an update."""
    return await _roles.permissions(uow)


# ---------------------------------------------------------------- نقش


@router.get("/core/roles", operation_id="core_role_list")
@hk_route(permission="core.role.read", tx=TxMode.READ)
async def list_roles(uow: Uow, req: Annotated[ListRequest, Depends(ROLES.request)]) -> Page[RoleSummary]:
    """Built-in roles and the roles of this workspace."""
    return await ROLES.page(uow, _roles.roles(uow), req, RoleSummary.from_row)


@router.post("/core/roles", operation_id="core_role_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission="core.role.manage", tx=TxMode.WRITE)
async def create_role(uow: Uow, body: RoleIn, response: Response) -> RoleOut:
    """Create a role. Needs a second factor of the last 15 minutes, and every permission of the role yourself."""
    created = await _roles.create(uow, body)
    response.headers["Location"] = f"/api/v1/core/roles/{created.id}"
    return created


@router.get("/core/roles/{id}", operation_id="core_role_get")
@hk_route(permission="core.role.read", tx=TxMode.READ)
async def get_role(uow: Uow, id: UUID) -> RoleOut:
    """One role with its permissions."""
    return await _roles.get(uow, id)


@router.patch("/core/roles/{id}", operation_id="core_role_update")
@hk_route(permission="core.role.manage", tx=TxMode.WRITE)
async def update_role(uow: Uow, id: UUID, body: RolePatch, expected_version: IfMatch) -> RoleOut:
    """Rename, switch off or switch on a role of this workspace. Built-in roles do not change."""
    return await _roles.update(uow, id, body, expected_version=expected_version)


@router.delete("/core/roles/{id}", operation_id="core_role_delete", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission="core.role.manage", tx=TxMode.WRITE)
async def delete_role(uow: Uow, id: UUID, expected_version: IfMatch) -> None:
    """Take the role from all its members and switch it off. The row stays for the audit log."""
    await _roles.delete(uow, id, expected_version=expected_version)


@router.put("/core/roles/{id}/permissions", operation_id="core_role_permissions_set")
@hk_route(permission="core.role.manage", tx=TxMode.WRITE)
async def set_role_permissions(uow: Uow, id: UUID, body: RolePermissionsIn, expected_version: IfMatch) -> RoleOut:
    """Replace the permissions of a role of this workspace. Its members have the new access from their next request.
    You need every added permission yourself."""
    return await _roles.set_permissions(uow, id, body, expected_version=expected_version)


# ---------------------------------------------------------------- انتساب


@router.get("/core/members/{id}/effective-permissions", operation_id="core_member_permissions_get")
@hk_route(permission=None, tx=TxMode.READ)
async def get_effective_permissions(uow: Uow, id: UUID) -> EffectivePermissionsOut:
    """The roles of a member and what they add up to. Everyone sees their own; others, and an API key, need
    `core.role.read`."""
    return await _roles.effective_for_member(uow, id)


@router.post(
    "/core/members/{id}/role-assignments",
    operation_id="core_role_assignment_create",
    status_code=status.HTTP_201_CREATED,
)
@hk_route(permission="core.role.assign", tx=TxMode.WRITE)
async def create_role_assignment(uow: Uow, id: UUID, body: RoleAssignmentIn) -> RoleAssignmentCreated:
    """Give an active member a role, for the whole workspace or limited to companies, branches and so on. You need
    every permission of the role yourself, for the same places and the same period. Only an owner gives the owner role,
    and nobody else gives themselves a role."""
    return await _roles.assign(uow, id, body)


@router.delete(
    "/core/role-assignments/{id}", operation_id="core_role_assignment_revoke", status_code=status.HTTP_204_NO_CONTENT
)
@hk_route(permission="core.role.assign", tx=TxMode.WRITE)
async def revoke_role_assignment(uow: Uow, id: UUID) -> None:
    """Take a role back. Works from the member's next request. You can take back what you could give."""
    await _roles.unassign(uow, id)


# ---------------------------------------------------------------- تفکیک وظیفه


@router.get("/core/sod-rules", operation_id="core_sod_rule_list")
@hk_route(permission="core.sod.manage", tx=TxMode.READ)
async def list_sod_rules(uow: Uow, req: Annotated[ListRequest, Depends(RULES.request)]) -> Page[SodRuleOut]:
    """Separation-of-duties rules."""
    return await RULES.page(uow, _sod.rules(uow), req, SodRuleOut.from_row)


@router.post("/core/sod-rules", operation_id="core_sod_rule_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission="core.sod.manage", tx=TxMode.WRITE)
async def create_sod_rule(uow: Uow, body: SodRuleIn) -> SodRuleOut:
    """Create a rule. Nobody loses access: see `/core/sod-conflicts` for members who already break it."""
    return await _sod.create_rule(uow, body)


@router.patch("/core/sod-rules/{id}", operation_id="core_sod_rule_update")
@hk_route(permission="core.sod.manage", tx=TxMode.WRITE)
async def update_sod_rule(uow: Uow, id: UUID, body: SodRulePatch, expected_version: IfMatch) -> SodRuleOut:
    """Rename a rule, switch it on or off, or change how strict it is."""
    return await _sod.update_rule(uow, id, body, expected_version=expected_version)


@router.get("/core/sod-conflicts", operation_id="core_sod_conflict_list")
@hk_route(permission="core.sod.manage", tx=TxMode.READ)
async def list_sod_conflicts(uow: Uow) -> SodConflictsOut:
    """Members who hold two permissions that a rule keeps apart, with roles that have not started yet."""
    return await _roles.sod_conflicts(uow)
