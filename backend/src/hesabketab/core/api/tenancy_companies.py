"""شرکت و شعبه (۰۲ §۶). سقف طرح را خود پایگاه داده هنگام COMMIT می‌سنجد (`core.entitlement.limit_reached`)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final, Literal, Self
from uuid import UUID

from pydantic import Field, StrictBool, model_validator
from sqlalchemy import RowMapping, Select, select

from hesabketab.contracts.dto import Dto
from hesabketab.contracts.fiscal import FirstFiscalYear
from hesabketab.core.api.authz import AuthzService, ScopeColumns, ScopedQuery, critical_actor
from hesabketab.core.api.tenancy import CompanyHook, CompanyInput
from hesabketab.core.domain.tenancy import CompanyKind
from hesabketab.core.domain.tenancy_names import CompanyCode, EconomicCode, NationalId, VisibleName, valid_national_id
from hesabketab.core.infra.authz import in_scope
from hesabketab.core.infra.tables_tenancy import BRANCH, COMPANY
from hesabketab.core.infra.tenancy_companies import (
    active_branches,
    active_companies,
    find_branch,
    find_company,
    insert_branch,
    insert_company,
    known_company,
    lock_companies,
)
from hesabketab.kernel.db.uow import AuditEntry, UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.installed import InstalledModules, installed_modules

__all__ = [
    "MAIN_BRANCH",
    "BranchCreate",
    "BranchOut",
    "BranchPatch",
    "BranchService",
    "CompanyCreate",
    "CompanyOut",
    "CompanyPatch",
    "CompanyService",
    "MyBranch",
    "MyCompany",
    "WorkplaceService",
]

EntityType = Literal["legal", "natural"]
MAIN_BRANCH: Final = ("main", "شعبهٔ مرکزی")  # همان که `core.provision_tenant` برای نخستین شرکت می‌سازد
_MANAGE_COMPANY = "core.company.manage"
_MANAGE_BRANCH = "core.branch.manage"
_COMPANIES = ScopedQuery(_MANAGE_COMPANY, ScopeColumns(company_id=COMPANY.c.id))
_BRANCHES = ScopedQuery(_MANAGE_BRANCH, ScopeColumns(company_id=BRANCH.c.company_id, branch_id=BRANCH.c.id))
_CLEARABLE = frozenset({"legal_name", "national_id", "economic_code"})
# شناسهٔ ملی شخص حقیقی دادهٔ شخصی است؛ ممیزی می‌گوید عوض شد، نه از چه به چه
_UNLOGGED = frozenset({"national_id", "economic_code"})


class CompanyCreate(Dto):
    code: CompanyCode = Field(description="Short code of the company. It cannot be changed later.")
    name: VisibleName
    legal_name: VisibleName | None = Field(default=None, description="Registered name on official documents.")
    entity_type: EntityType = "legal"
    national_id: NationalId | None = Field(
        default=None, description="11 digits for a legal person, 10 digits for a natural person."
    )
    economic_code: EconomicCode | None = Field(default=None, description="11 or 14 digits.")
    first_fiscal_year: FirstFiscalYear | None = Field(
        default=None,
        description="When it is not the current Jalali year. A fiscal year cannot be changed or deleted later.",
    )

    @model_validator(mode="after")
    def _matching_id(self) -> Self:
        if self.national_id is not None and not valid_national_id(self.entity_type, self.national_id):
            raise ValueError("the national id does not belong to this kind of person")
        return self


class CompanyPatch(Dto):
    """Only the given fields change. `null` clears a field that may be empty."""

    name: VisibleName | None = None
    legal_name: VisibleName | None = None
    entity_type: EntityType | None = None
    national_id: NationalId | None = None
    economic_code: EconomicCode | None = None
    is_active: StrictBool | None = None


class CompanyOut(Dto):
    id: UUID
    code: str
    name: str
    legal_name: str | None
    entity_type: EntityType
    national_id: str | None
    economic_code: str | None
    base_currency: str
    kind: CompanyKind
    is_active: bool
    created_at: datetime
    row_version: int


class BranchCreate(Dto):
    company_id: UUID
    code: CompanyCode = Field(description="Short code of the branch in its company. It cannot be changed later.")
    name: VisibleName


class BranchPatch(Dto):
    name: VisibleName | None = None
    is_active: StrictBool | None = None


class BranchOut(Dto):
    id: UUID
    company_id: UUID
    code: str
    name: str
    is_active: bool
    created_at: datetime
    row_version: int


class MyCompany(Dto):
    id: UUID
    code: str
    name: str
    base_currency: str
    kind: CompanyKind
    is_active: bool


class MyBranch(Dto):
    id: UUID
    company_id: UUID
    code: str
    name: str
    is_active: bool


class WorkplaceService:
    """انتخابگر شرکت و شعبه برای هر عضو. فقط نام جایی را می‌دهد که در آن کاری دارد، نه هویت قانونی شرکت."""

    def __init__(self) -> None:
        self._authz = AuthzService()

    async def companies(self, uow: UnitOfWork) -> Select[Any]:
        reach = (await self._authz.effective(uow)).reach("company")
        return select(*_shown(COMPANY, MyCompany)).where(in_scope(reach, ScopeColumns(company_id=COMPANY.c.id)))

    async def branches(self, uow: UnitOfWork) -> Select[Any]:
        reach = (await self._authz.effective(uow)).reach("company", "branch")
        columns = ScopeColumns(company_id=BRANCH.c.company_id, branch_id=BRANCH.c.id)
        return select(*_shown(BRANCH, MyBranch)).where(in_scope(reach, columns))


class CompanyService:
    def __init__(self, modules: InstalledModules | None = None) -> None:
        self._modules = modules

    async def companies(self, uow: UnitOfWork) -> Select[Any]:
        return await _COMPANIES.apply(uow, select(*_shown(COMPANY, CompanyOut)))

    async def get(self, uow: UnitOfWork, company_id: UUID) -> CompanyOut:
        stmt = (await self.companies(uow)).where(COMPANY.c.id == company_id)
        row = (await uow.session.execute(stmt)).mappings().one_or_none()
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return _company(row)

    async def create(self, uow: UnitOfWork, body: CompanyCreate, *, kind: CompanyKind = "live") -> CompanyOut:
        """شرکت، شعبهٔ مرکزی آن و کار هر ماژول برای شرکت تازه در یک تراکنش. `kind="rehearsal"` فقط برای تمرین انتقال
        داده است و مسیر HTTP آن را نمی‌پذیرد."""
        by = await critical_actor(uow, _MANAGE_COMPANY)
        row = await insert_company(uow, {**body.model_dump(exclude={"first_fiscal_year"}), "kind": kind})
        company_id: UUID = row["id"]
        code, name = MAIN_BRANCH
        await insert_branch(uow, {"company_id": company_id, "code": code, "name": name})
        details = {"code": row["code"], "name": row["name"], "kind": kind}
        _record(uow, "core.company.created", "core.company", company_id, company_id, details)
        company = CompanyInput(
            company_id=company_id,
            code=row["code"],
            name=row["name"],
            kind=kind,
            created_by=by,
            first_fiscal_year=body.first_fiscal_year,
        )
        modules = self._modules or installed_modules()
        for module in modules:
            if module.on_company_created is not None:
                hook: CompanyHook = modules.resolve(module.on_company_created)
                await hook(uow, company)
        return _company(row)

    async def update(
        self, uow: UnitOfWork, company_id: UUID, body: CompanyPatch, *, expected_version: int
    ) -> CompanyOut:
        changes = _changes(body)
        if changes.get("is_active") is False:
            await lock_companies(uow)
        scope = ScopeRef(company_id=company_id)
        before = await find_company(uow, company_id)
        if before is None or not await current_authorizer().holds(uow, _MANAGE_COMPANY, scope):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        await critical_actor(uow, _MANAGE_COMPANY, scope)
        entity_type, national_id = (changes.get(k, before[k]) for k in ("entity_type", "national_id"))
        if changes.keys() & {"entity_type", "national_id"} and national_id is not None:
            _check_national_id(entity_type, national_id)
        closes = changes.get("is_active") is False and before["is_active"] and before["kind"] == "live"
        if closes and await active_companies(uow) <= 1:
            raise ProblemError(ErrorCode.COMPANY_LAST_ACTIVE)
        row = await update_versioned(uow, COMPANY, id=company_id, expected_version=expected_version, values=changes)
        _record(uow, "core.company.updated", "core.company", company_id, company_id, _difference(before, row))
        return _company(row)


class BranchService:
    async def branches(self, uow: UnitOfWork) -> Select[Any]:
        return await _BRANCHES.apply(uow, select(*_shown(BRANCH, BranchOut)))

    async def get(self, uow: UnitOfWork, branch_id: UUID) -> BranchOut:
        stmt = (await self.branches(uow)).where(BRANCH.c.id == branch_id)
        row = (await uow.session.execute(stmt)).mappings().one_or_none()
        if row is None:
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        return _branch(row)

    async def create(self, uow: UnitOfWork, body: BranchCreate) -> BranchOut:
        await current_authorizer().require(uow, _MANAGE_BRANCH, ScopeRef(company_id=body.company_id))
        if not await known_company(uow, body.company_id):
            error = FieldError(pointer="/company_id", code=ErrorCode.REFERENCE_NOT_FOUND)
            raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])
        row = await insert_branch(uow, body.model_dump())
        details = {"code": row["code"], "name": row["name"]}
        _record(uow, "core.branch.created", "core.branch", row["id"], row["company_id"], details)
        return _branch(row)

    async def update(self, uow: UnitOfWork, branch_id: UUID, body: BranchPatch, *, expected_version: int) -> BranchOut:
        changes = _changes(body)
        if changes.get("is_active") is False:
            await lock_companies(uow)
        before = await find_branch(uow, branch_id)
        scope = None if before is None else ScopeRef(company_id=before["company_id"], branch_id=branch_id)
        if before is None or not await current_authorizer().holds(uow, _MANAGE_BRANCH, scope):
            raise ProblemError(ErrorCode.RESOURCE_NOT_FOUND)
        closes = changes.get("is_active") is False and before["is_active"]
        if closes and await active_branches(uow, before["company_id"]) <= 1:
            raise ProblemError(ErrorCode.BRANCH_LAST_ACTIVE)
        row = await update_versioned(uow, BRANCH, id=branch_id, expected_version=expected_version, values=changes)
        details = _difference(before, row)
        _record(uow, "core.branch.updated", "core.branch", branch_id, before["company_id"], details)
        return _branch(row)


def _shown(table: Any, model: type[Dto]) -> list[Any]:
    return [table.c[name] for name in model.model_fields]


def _company(row: Mapping[Any, Any] | RowMapping) -> CompanyOut:
    return CompanyOut(**{name: row[name] for name in CompanyOut.model_fields})


def _branch(row: Mapping[Any, Any] | RowMapping) -> BranchOut:
    return BranchOut(**{name: row[name] for name in BranchOut.model_fields})


def _changes(body: Dto) -> dict[str, Any]:
    given = body.model_dump(exclude_unset=True)
    changes = {name: value for name, value in given.items() if value is not None or name in _CLEARABLE}
    if not changes:
        raise ProblemError(ErrorCode.VALIDATION_FAILED)
    return changes


def _check_national_id(entity_type: str, value: str) -> None:
    if not valid_national_id(entity_type, value):
        error = FieldError(pointer="/national_id", code=ErrorCode.VALIDATION_INVALID)
        raise ProblemError(ErrorCode.VALIDATION_FAILED, errors=[error])


def _difference(before: RowMapping, after: RowMapping) -> dict[str, Any]:
    ignored = {"row_version", "created_at"}
    changed = [name for name in after if name not in ignored and before[name] != after[name]]
    return {"changes": {n: "changed" if n in _UNLOGGED else [before[n], after[n]] for n in changed}}


def _record(
    uow: UnitOfWork, action: str, resource_type: str, resource_id: UUID, company_id: UUID, details: dict[str, Any]
) -> None:
    uow.record_audit(
        AuditEntry(
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            company_id=company_id,
            branch_id=resource_id if resource_type == "core.branch" else None,
            details=details,
        )
    )
