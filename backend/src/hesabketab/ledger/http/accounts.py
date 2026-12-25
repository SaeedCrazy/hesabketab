"""مسیرهای کدینگ (۰۳ §۶): قالب، سطح، پیکربندی شرکت، حساب و قاعدهٔ بُعد."""

from __future__ import annotations

from typing import Annotated, Any, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response, status
from sqlalchemy import Select, any_

from hesabketab.core.api import ScopeColumns, ScopedQuery
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import (
    FilterField,
    FilterSpec,
    KeysetQuery,
    ListRequest,
    Op,
    SortSpec,
    choice,
    searchable,
)
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route
from hesabketab.ledger.api.access import ACCOUNT_MANAGE, ACCOUNT_READ, COA_SETUP, permit
from hesabketab.ledger.api.accounts import (
    AccountCreate,
    AccountDimensionRulesIn,
    AccountDimensionRulesOut,
    AccountIn,
    AccountMove,
    AccountNode,
    AccountOut,
    AccountService,
    AccountTreeOut,
    AccountUpdate,
    ChartCopyOut,
    ChartResult,
    CoaTemplateOut,
    CopyChartIn,
    ExtensionApply,
    TemplateApply,
)
from hesabketab.ledger.api.company import (
    CoaLevelsIn,
    CoaLevelsOut,
    CompanyConfigOut,
    CompanyConfigPatch,
    CompanyConfigService,
)
from hesabketab.ledger.api.mapping import MappingService, TemplateCoverageOut
from hesabketab.ledger.domain.accounts import AccountKind, AccountType, Nature, PostingPolicy
from hesabketab.ledger.domain.fields import CatalogCode, NameList, names_of
from hesabketab.ledger.infra.accounts import AccountRepository
from hesabketab.ledger.infra.company import CompanyLock
from hesabketab.ledger.infra.tables_master import ACCOUNT, COA_TEMPLATE

__all__ = ["router"]

router = APIRouter(tags=["ledger"])
_service = AccountService()
_config = CompanyConfigService()
_mapping = MappingService()
_accounts = AccountRepository()
_A = ACCOUNT.c
_IN_SCOPE: Final = ScopedQuery(ACCOUNT_READ, ScopeColumns(company_id=_A.company_id))

ACCOUNTS = KeysetQuery(
    SortSpec({"code": _A.code, "name": _A.name}, id=_A.id, default="code"),
    FilterSpec(
        {
            "parent_id": choice(_A.parent_id, UUID, nullable=True),
            "level": choice(_A.level, int),
            "kind": choice(_A.kind, AccountKind),
            "account_type": choice(_A.account_type, AccountType),
            "nature": choice(_A.nature, Nature),
            "role": choice(_A.role, str, nullable=True),
            "tag": FilterField(any_(_A.tags), str, frozenset({Op.EQ})),
            "posting_policy": choice(_A.posting_policy, PostingPolicy),
            "is_active": choice(_A.is_active, bool),
            "legacy_code": choice(_A.legacy_code, str, nullable=True),
            "name": searchable(_A.name_search),
        },
        search=[_A.name_search, _A.code],
    ),
)

# هر کد چند نسخه دارد؛ نسخه ترتیب را یکتا می‌کند
TEMPLATES = KeysetQuery(SortSpec({"code": COA_TEMPLATE.c.code}, id=COA_TEMPLATE.c.version, default="code"))

ModuleList = Annotated[
    NameList | None, Query(description="Module names separated by commas; every module when omitted.")
]
TemplateVersion = Annotated[int, Path(ge=1, le=100_000)]


async def _visible(uow: UnitOfWork, stmt: Select[Any], company_id: UUID) -> Select[Any]:
    scoped = await _IN_SCOPE.apply(uow, stmt)
    await permit(uow, ACCOUNT_READ, company_id)
    return scoped


async def _permit_account(uow: UnitOfWork, permission: str, account_id: UUID) -> UUID:
    company_id = (await _service.get(uow, account_id)).company_id
    await permit(uow, permission, company_id)
    return company_id


# ---------------------------------------------------------------- قالب


@router.get("/ledger/coa-templates", operation_id="ledger_coa_template_list")
@hk_route(permission=ACCOUNT_READ, tx=TxMode.READ)
async def list_templates(uow: Uow, req: Annotated[ListRequest, Depends(TEMPLATES.request)]) -> Page[CoaTemplateOut]:
    """Published chart templates. `confidence: low` means that no official accountant has signed the chart yet."""
    return await TEMPLATES.page(uow, _accounts.templates(), req, CoaTemplateOut.from_row)


@router.get("/ledger/coa-templates/{code}/{version}/coverage", operation_id="ledger_coa_template_coverage")
@hk_route(permission=ACCOUNT_READ, tx=TxMode.READ)
async def template_coverage(
    uow: Uow, code: Annotated[CatalogCode, Path()], version: TemplateVersion, modules: ModuleList = None
) -> TemplateCoverageOut:
    """Posting keys that a template leaves without a default account."""
    return await _mapping.check_template(uow, code, version, names_of(modules))


@router.post("/ledger/companies/{id}/coa/apply-template", operation_id="ledger_coa_apply_template")
@hk_route(permission=COA_SETUP, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def apply_template(uow: Uow, id: UUID, body: TemplateApply) -> ChartResult:
    """Build the chart of a company from a template: levels, accounts, dimension rules and mappings."""
    await permit(uow, COA_SETUP, id, CompanyLock.CHART, CompanyLock.MAPPING)
    added = await _service.apply_template(
        uow, id, body.code, body.version, modules=body.modules, replace_unused=body.replace_unused
    )
    return ChartResult(company_id=id, accounts_added=added)


@router.post("/ledger/companies/{id}/coa/apply-extension", operation_id="ledger_coa_apply_extension")
@hk_route(permission=COA_SETUP, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def apply_extension(uow: Uow, id: UUID, body: ExtensionApply) -> ChartResult:
    """Add the accounts of a trade to the base chart. Applying the same version again adds nothing."""
    await permit(uow, COA_SETUP, id, CompanyLock.CHART, CompanyLock.MAPPING)
    return ChartResult(company_id=id, accounts_added=await _service.apply_extension(uow, id, body.code, body.version))


@router.post("/ledger/companies/{id}/coa/copy-from/{source_company_id}", operation_id="ledger_coa_copy")
@hk_route(permission=COA_SETUP, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def copy_chart(uow: Uow, id: UUID, source_company_id: UUID, body: CopyChartIn) -> ChartCopyOut:
    """Copy the chart of another company of the same business.

    Rules tied to a branch or a dimension value of that company are left out, and so are defaults that only it has. The
    answer counts both, so that you know what is left to set up.
    """
    await permit(uow, ACCOUNT_READ, source_company_id)
    await permit(uow, COA_SETUP, id)
    return await _service.copy_chart(uow, source_company_id, id, replace_unused=body.replace_unused)


# ---------------------------------------------------------------- سطح و پیکربندی


@router.get("/ledger/companies/{id}/coa/levels", operation_id="ledger_coa_levels_get")
@hk_route(permission=ACCOUNT_READ, tx=TxMode.READ)
async def get_levels(uow: Uow, id: UUID) -> CoaLevelsOut:
    """Levels of the chart and how many digits each adds to the account code."""
    await permit(uow, ACCOUNT_READ, id)
    return await _config.levels(uow, id)


@router.put("/ledger/companies/{id}/coa/levels", operation_id="ledger_coa_levels_set")
@hk_route(permission=COA_SETUP, tx=TxMode.WRITE)
async def set_levels(uow: Uow, id: UUID, body: CoaLevelsIn, expected_version: IfMatch) -> CoaLevelsOut:
    """Rename levels freely; change their number or length only while every existing code stays valid."""
    await permit(uow, COA_SETUP, id, CompanyLock.CHART)
    return await _config.set_levels(uow, id, body, expected_version)


@router.get("/ledger/companies/{id}/config", operation_id="ledger_company_config_get")
@hk_route(permission=ACCOUNT_READ, tx=TxMode.READ)
async def get_config(uow: Uow, id: UUID) -> CompanyConfigOut:
    """Ledger settings of a company: official book levels, exchange rounding and the modules in use."""
    await permit(uow, ACCOUNT_READ, id)
    return await _config.get(uow, id)


@router.patch("/ledger/companies/{id}/config", operation_id="ledger_company_config_update")
@hk_route(permission=COA_SETUP, tx=TxMode.WRITE)
async def update_config(uow: Uow, id: UUID, body: CompanyConfigPatch, expected_version: IfMatch) -> CompanyConfigOut:
    """Change the ledger settings of a company."""
    await permit(uow, COA_SETUP, id, CompanyLock.CHART)
    return await _config.update(uow, id, body, expected_version)


# ---------------------------------------------------------------- حساب


@router.get("/ledger/companies/{id}/accounts", operation_id="ledger_account_list")
@hk_route(permission=ACCOUNT_READ, tx=TxMode.READ)
async def list_accounts(uow: Uow, id: UUID, req: Annotated[ListRequest, Depends(ACCOUNTS.request)]) -> Page[AccountOut]:
    """Accounts of a company. `q` finds words of the Persian or English name and parts of the code."""
    stmt = await _visible(uow, _accounts.listing(id), id)
    return await ACCOUNTS.page(uow, stmt, req, AccountOut.from_row)


@router.get("/ledger/companies/{id}/accounts/tree", operation_id="ledger_account_tree")
@hk_route(permission=ACCOUNT_READ, tx=TxMode.READ)
async def account_tree(
    uow: Uow, id: UUID, active_only: Annotated[bool, Query(description="Leave inactive accounts out.")] = False
) -> AccountTreeOut:
    """The whole chart in one answer, every parent before its children."""
    stmt = await _visible(uow, _accounts.tree(id), id)
    if active_only:
        stmt = stmt.where(_A.is_active)
    rows = (await uow.session.execute(stmt)).mappings()
    return AccountTreeOut(company_id=id, accounts=[AccountNode.model_construct(**row) for row in rows])


@router.post(
    "/ledger/companies/{id}/accounts", operation_id="ledger_account_create", status_code=status.HTTP_201_CREATED
)
@hk_route(permission=ACCOUNT_MANAGE, tx=TxMode.WRITE)
async def create_account(uow: Uow, id: UUID, body: AccountIn, response: Response) -> AccountOut:
    """Add an account below a group account, or a first level account."""
    await permit(uow, ACCOUNT_MANAGE, id)
    created = await _service.create(uow, AccountCreate(company_id=id, **body.model_dump()))
    response.headers["Location"] = f"/api/v1/ledger/accounts/{created.id}"
    return created


@router.get("/ledger/accounts/{id}", operation_id="ledger_account_get")
@hk_route(permission=ACCOUNT_READ, tx=TxMode.READ)
async def get_account(uow: Uow, id: UUID) -> AccountOut:
    """One account."""
    await _permit_account(uow, ACCOUNT_READ, id)
    return await _service.get(uow, id)


@router.patch("/ledger/accounts/{id}", operation_id="ledger_account_update")
@hk_route(permission=ACCOUNT_MANAGE, tx=TxMode.WRITE)
async def update_account(uow: Uow, id: UUID, body: AccountUpdate, expected_version: IfMatch) -> AccountOut:
    """Change an account. Once it has postings its type, kind and posting policy are fixed."""
    await _permit_account(uow, ACCOUNT_MANAGE, id)
    return await _service.update(uow, id, body, expected_version)


@router.delete("/ledger/accounts/{id}", operation_id="ledger_account_delete", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission=ACCOUNT_MANAGE, tx=TxMode.WRITE)
async def delete_account(uow: Uow, id: UUID, expected_version: IfMatch) -> None:
    """Delete an account that was never used. Deactivate any other account instead."""
    await _permit_account(uow, ACCOUNT_MANAGE, id)
    await _service.delete(uow, id, expected_version)


@router.post("/ledger/accounts/{id}/move", operation_id="ledger_account_move")
@hk_route(permission=ACCOUNT_MANAGE, tx=TxMode.WRITE)
async def move_account(uow: Uow, id: UUID, body: AccountMove) -> AccountOut:
    """Put an account and all accounts below it under another parent of the same type, with new codes.

    Balances stay with their accounts. Accounts with postings in a closed or finalized period cannot move.
    """
    await _permit_account(uow, ACCOUNT_MANAGE, id)
    return await _service.move(uow, id, body.new_parent_id, body.new_code)


@router.get("/ledger/accounts/{id}/dimension-rules", operation_id="ledger_account_dimension_rules_get")
@hk_route(permission=ACCOUNT_READ, tx=TxMode.READ)
async def get_dimension_rules(uow: Uow, id: UUID) -> AccountDimensionRulesOut:
    """Which dimensions the lines of this account need or refuse. The ETag is that of the account."""
    await _permit_account(uow, ACCOUNT_READ, id)
    return await _service.dimension_rules(uow, id)


@router.put("/ledger/accounts/{id}/dimension-rules", operation_id="ledger_account_dimension_rules_set")
@hk_route(permission=ACCOUNT_MANAGE, tx=TxMode.WRITE)
async def set_dimension_rules(
    uow: Uow, id: UUID, body: AccountDimensionRulesIn, expected_version: IfMatch
) -> AccountDimensionRulesOut:
    """Replace the dimension rules of an account. They apply from the next journal; old lines stay as they are."""
    await _permit_account(uow, ACCOUNT_MANAGE, id)
    await _service.set_dimension_rules(uow, id, dict(body.rules), row_version=expected_version)
    return await _service.dimension_rules(uow, id)
