"""مسیرهای شرکت، شعبه، راه‌اندازی نخستین و وظیفه‌های تنظیم (۰۲ §۶)."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from hesabketab.core.api.tenancy_companies import (
    BranchCreate,
    BranchOut,
    BranchPatch,
    BranchService,
    CompanyCreate,
    CompanyOut,
    CompanyPatch,
    CompanyService,
    MyBranch,
    MyCompany,
    WorkplaceService,
)
from hesabketab.core.api.tenancy_setup import OnboardingOut, OnboardingService, ReadinessService, SetupTasksOut
from hesabketab.core.infra.tables_tenancy import BRANCH, COMPANY
from hesabketab.core.infra.tenancy_routing import routing_lifespan
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"], lifespan=routing_lifespan)
_companies = CompanyService()
_branches = BranchService()
_workplaces = WorkplaceService()
_onboarding = OnboardingService()
_readiness = ReadinessService()
_C, _B = COMPANY.c, BRANCH.c

COMPANIES = KeysetQuery(
    SortSpec({"code": _C.code, "name": _C.name, "created_at": _C.created_at}, id=_C.id, default="code"),
    FilterSpec({"is_active": choice(_C.is_active, bool), "kind": choice(_C.kind, str)}),
)
BRANCHES = KeysetQuery(
    SortSpec({"code": _B.code, "name": _B.name, "created_at": _B.created_at}, id=_B.id, default="code"),
    FilterSpec({"company_id": choice(_B.company_id, UUID), "is_active": choice(_B.is_active, bool)}),
)


@router.get("/me/companies", operation_id="core_me_company_list")
@hk_route(permission=None, tx=TxMode.READ)
async def list_my_companies(uow: Uow, req: Annotated[ListRequest, Depends(COMPANIES.request)]) -> Page[MyCompany]:
    """The companies you have something to do in, for the company picker. Any role of a company is enough."""
    return await COMPANIES.page(uow, await _workplaces.companies(uow), req, MyCompany)


@router.get("/me/branches", operation_id="core_me_branch_list")
@hk_route(permission=None, tx=TxMode.READ)
async def list_my_branches(uow: Uow, req: Annotated[ListRequest, Depends(BRANCHES.request)]) -> Page[MyBranch]:
    """The branches you have something to do in, for the branch picker."""
    return await BRANCHES.page(uow, await _workplaces.branches(uow), req, MyBranch)


@router.get("/core/companies", operation_id="core_company_list")
@hk_route(permission="core.company.manage", tx=TxMode.READ)
async def list_companies(uow: Uow, req: Annotated[ListRequest, Depends(COMPANIES.request)]) -> Page[CompanyOut]:
    """Companies you manage, trial companies of a data migration (`kind=rehearsal`) included."""
    return await COMPANIES.page(uow, await _companies.companies(uow), req, CompanyOut)


@router.post("/core/companies", operation_id="core_company_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission="core.company.manage", tx=TxMode.WRITE)
async def create_company(uow: Uow, body: CompanyCreate) -> CompanyOut:
    """Add a company with its main branch and the basic data of every module. Needs a second factor of the last
    15 minutes and a role for the whole workspace."""
    return await _companies.create(uow, body)


@router.get("/core/companies/{id}", operation_id="core_company_get")
@hk_route(permission="core.company.manage", tx=TxMode.READ)
async def get_company(uow: Uow, id: UUID) -> CompanyOut:
    """One company with its legal identity."""
    return await _companies.get(uow, id)


@router.patch("/core/companies/{id}", operation_id="core_company_update")
@hk_route(permission="core.company.manage", tx=TxMode.WRITE)
async def update_company(uow: Uow, id: UUID, body: CompanyPatch, expected_version: IfMatch) -> CompanyOut:
    """Change the names and legal identity, or close and reopen a company. Needs a second factor of the last
    15 minutes."""
    return await _companies.update(uow, id, body, expected_version=expected_version)


@router.get("/core/branches", operation_id="core_branch_list")
@hk_route(permission="core.branch.manage", tx=TxMode.READ)
async def list_branches(uow: Uow, req: Annotated[ListRequest, Depends(BRANCHES.request)]) -> Page[BranchOut]:
    """Branches of the companies you manage."""
    return await BRANCHES.page(uow, await _branches.branches(uow), req, BranchOut)


@router.post("/core/branches", operation_id="core_branch_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission="core.branch.manage", tx=TxMode.WRITE)
async def create_branch(uow: Uow, body: BranchCreate) -> BranchOut:
    """Add a branch. A plan that is full answers `402 core.entitlement.limit_reached`."""
    return await _branches.create(uow, body)


@router.get("/core/branches/{id}", operation_id="core_branch_get")
@hk_route(permission="core.branch.manage", tx=TxMode.READ)
async def get_branch(uow: Uow, id: UUID) -> BranchOut:
    """One branch."""
    return await _branches.get(uow, id)


@router.patch("/core/branches/{id}", operation_id="core_branch_update")
@hk_route(permission="core.branch.manage", tx=TxMode.WRITE)
async def update_branch(uow: Uow, id: UUID, body: BranchPatch, expected_version: IfMatch) -> BranchOut:
    """Rename a branch, or close and reopen it."""
    return await _branches.update(uow, id, body, expected_version=expected_version)


@router.get("/core/onboarding", operation_id="core_onboarding_get")
@hk_route(permission="core.member.read", tx=TxMode.READ)
async def get_onboarding(uow: Uow) -> OnboardingOut:
    """The first steps of a new workspace. The state of every step is read from the data itself."""
    return await _onboarding.steps(uow)


@router.get("/core/setup-tasks", operation_id="core_setup_task_list")
@hk_route(permission="core.setting.read", tx=TxMode.READ)
async def list_setup_tasks(
    uow: Uow, company_id: Annotated[UUID, Query(description="The company whose settings are checked.")]
) -> SetupTasksOut:
    """Settings that are still missing in a company. The operations that need them answer `409 core.setup.required`
    before they start."""
    return await _readiness.visible_tasks(uow, company_id)
