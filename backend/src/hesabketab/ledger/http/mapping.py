"""مسیرهای نگاشت حساب (۰۳ §۶): کلیدها، قاعده‌ها، آزمون حل حساب و آمادگی."""

from __future__ import annotations

from typing import Annotated, Any, Final
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Response, status
from sqlalchemy import Select

from hesabketab.contracts.dto import IsoDate
from hesabketab.core.api import ScopeColumns, ScopedQuery
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.etag import IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route
from hesabketab.ledger.api.access import MAPPING_MANAGE, MAPPING_READ, permit
from hesabketab.ledger.api.mapping import (
    MappingCoverageOut,
    MappingResolveIn,
    MappingResolveOut,
    MappingService,
    MappingTasksOut,
    PostingKeyOut,
    PostingRuleIn,
    PostingRuleOut,
    PostingRulePatch,
)
from hesabketab.ledger.domain.fields import ModuleName, NameList, names_of
from hesabketab.ledger.infra.company import CompanyLock
from hesabketab.ledger.infra.mapping import MappingRepository
from hesabketab.ledger.infra.tables_master import POSTING_KEY, POSTING_RULE

__all__ = ["router"]

router = APIRouter(tags=["ledger"])
_service = MappingService()
_rules = MappingRepository()
_K, _R = POSTING_KEY.c, POSTING_RULE.c
_IN_SCOPE: Final = ScopedQuery(MAPPING_READ, ScopeColumns(company_id=_R.company_id))

KEYS = KeysetQuery(
    SortSpec({"key": _K.key, "owner_module": _K.owner_module}, id=_K.key, default="key"),
    FilterSpec({"owner_module": choice(_K.owner_module, str), "is_required": choice(_K.is_required, bool)}),
)
RULES = KeysetQuery(
    SortSpec(
        {"posting_key": _R.posting_key, "priority": _R.priority, "valid_from": _R.valid_from},
        id=_R.id,
        default="posting_key,priority,valid_from",
    ),
    FilterSpec(
        {
            "posting_key": choice(_R.posting_key, str),
            "account_id": choice(_R.account_id, UUID),
            "is_active": choice(_R.is_active, bool),
            "valid_from": ranged(_R.valid_from, IsoDate),
            "valid_to": ranged(_R.valid_to, IsoDate),
        }
    ),
)
KeyList = Annotated[NameList | None, Query(description="Posting keys of one operation, separated by commas.")]
ModuleList = Annotated[NameList | None, Query(description="Module names separated by commas.")]


async def _permit_rule(uow: UnitOfWork, permission: str, rule_id: UUID, *locks: CompanyLock) -> None:
    await permit(uow, permission, (await _service.get_rule(uow, rule_id)).company_id, *locks)


async def _visible(uow: UnitOfWork, stmt: Select[Any], company_id: UUID) -> Select[Any]:
    scoped = await _IN_SCOPE.apply(uow, stmt)
    await permit(uow, MAPPING_READ, company_id)
    return scoped


@router.get("/ledger/posting-keys", operation_id="ledger_posting_key_list")
@hk_route(permission=MAPPING_READ, tx=TxMode.READ)
async def list_keys(uow: Uow, req: Annotated[ListRequest, Depends(KEYS.request)]) -> Page[PostingKeyOut]:
    """Every purpose for which some module needs an account. The catalogue comes with the product."""
    return await KEYS.page(uow, _rules.keys(), req, PostingKeyOut.from_row)


@router.get("/ledger/companies/{id}/posting-rules", operation_id="ledger_posting_rule_list")
@hk_route(permission=MAPPING_READ, tx=TxMode.READ)
async def list_rules(uow: Uow, id: UUID, req: Annotated[ListRequest, Depends(RULES.request)]) -> Page[PostingRuleOut]:
    """Rules that send a posting key of this company to an account."""
    return await RULES.page(uow, await _visible(uow, _rules.rules(id), id), req, PostingRuleOut.from_row)


@router.post(
    "/ledger/companies/{id}/posting-rules",
    operation_id="ledger_posting_rule_create",
    status_code=status.HTTP_201_CREATED,
)
@hk_route(permission=MAPPING_MANAGE, tx=TxMode.WRITE)
async def create_rule(uow: Uow, id: UUID, body: PostingRuleIn, response: Response) -> PostingRuleOut:
    """Add a rule. A rule without conditions is the default account of its key."""
    await permit(uow, MAPPING_MANAGE, id, CompanyLock.MAPPING)
    created = await _service.create_rule(uow, id, body)
    response.headers["Location"] = f"/api/v1/ledger/posting-rules/{created.id}"
    return created


@router.get("/ledger/posting-rules/{id}", operation_id="ledger_posting_rule_get")
@hk_route(permission=MAPPING_READ, tx=TxMode.READ)
async def get_rule(uow: Uow, id: UUID) -> PostingRuleOut:
    """One rule."""
    await _permit_rule(uow, MAPPING_READ, id)
    return await _service.get_rule(uow, id)


@router.patch("/ledger/posting-rules/{id}", operation_id="ledger_posting_rule_update")
@hk_route(permission=MAPPING_MANAGE, tx=TxMode.WRITE)
async def update_rule(uow: Uow, id: UUID, body: PostingRulePatch, expected_version: IfMatch) -> PostingRuleOut:
    """Change or end a rule. A required key never stays without an account: name the successor in the same request."""
    await _permit_rule(uow, MAPPING_MANAGE, id, CompanyLock.MAPPING)
    return await _service.update_rule(uow, id, body, expected_version)


@router.delete(
    "/ledger/posting-rules/{id}", operation_id="ledger_posting_rule_delete", status_code=status.HTTP_204_NO_CONTENT
)
@hk_route(permission=MAPPING_MANAGE, tx=TxMode.WRITE)
async def delete_rule(uow: Uow, id: UUID, expected_version: IfMatch) -> None:
    """Remove a rule. Posted journals keep their accounts."""
    await _permit_rule(uow, MAPPING_MANAGE, id, CompanyLock.MAPPING)
    await _service.delete_rule(uow, id, expected_version)


@router.post("/ledger/companies/{id}/posting-rules/resolve", operation_id="ledger_posting_rule_resolve")
@hk_route(permission=MAPPING_READ, tx=TxMode.READ, idempotency=Idem.NONE)
async def resolve(uow: Uow, id: UUID, body: MappingResolveIn) -> MappingResolveOut:
    """Try a posting key: which rule and account a document with these attributes would use."""
    await permit(uow, MAPPING_READ, id)
    return await _service.explain(uow, id, body)


@router.get("/ledger/companies/{id}/posting-rules/coverage", operation_id="ledger_mapping_coverage")
@hk_route(permission=MAPPING_READ, tx=TxMode.READ)
async def coverage(uow: Uow, id: UUID) -> MappingCoverageOut:
    """Keys of the modules in use that have no usable default account."""
    await permit(uow, MAPPING_READ, id)
    return MappingCoverageOut(company_id=id, missing=await _service.coverage(uow, id))


@router.get("/ledger/companies/{id}/mapping/readiness", operation_id="ledger_mapping_readiness")
@hk_route(permission=MAPPING_READ, tx=TxMode.READ)
async def readiness(
    uow: Uow,
    id: UUID,
    keys: KeyList = None,
    modules: ModuleList = None,
    on: Annotated[
        IsoDate | None,
        Query(
            description="First business day that must be mapped. When omitted, the start of the oldest fiscal year "
            "that still takes journals, or today if that is earlier."
        ),
    ] = None,
) -> MappingTasksOut:
    """What is left to map before an operation or a module can start. An empty list means ready."""
    await permit(uow, MAPPING_READ, id)
    day = on or await _service.reference_date(uow, id)
    tasks = await _service.readiness(uow, id, keys=names_of(keys), modules=names_of(modules), on=day)
    return MappingTasksOut(company_id=id, on=day, tasks=tasks)


@router.post(
    "/ledger/companies/{id}/mapping/modules/{module}",
    operation_id="ledger_mapping_module_enable",
    status_code=status.HTTP_204_NO_CONTENT,
)
@hk_route(permission=MAPPING_MANAGE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def enable_module(uow: Uow, id: UUID, module: Annotated[ModuleName, Path()]) -> None:
    """Make the keys of a module required for this company. Refused while one of them has no default account."""
    await permit(uow, MAPPING_MANAGE, id, CompanyLock.MAPPING)
    await _service.enable_module(uow, id, module)
