"""مسیرهای قواعد قانونی (۰۷ §۶-۱): بسته‌های نصب‌شده، تعریف‌ها، مقدار مؤثر، جایگزین‌ها و snapshot محاسبه."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, status

from hesabketab.contracts.dto import IsoDate
from hesabketab.core.api import ScopeColumns, ScopedQuery
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.authorizer import ScopeRef, current_authorizer
from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Idem, Uow, hk_route
from hesabketab.rules.api.base import (
    Confidence,
    EffectiveValueOut,
    OfficialValueOut,
    PackageDiffOut,
    PackageStatus,
    RulePackageOut,
    RuleParamOut,
    RulesService,
    SnapshotOut,
)
from hesabketab.rules.api.evaluator import RuleScope
from hesabketab.rules.api.overrides import OverrideIn, OverrideOut, OverrideStatus, RevokeIn, ScopeLevel
from hesabketab.rules.infra.tables_base import PACKAGE, PARAM_DEF, PARAM_OVERRIDE, PARAM_VALUE

__all__ = ["router"]

READ = "rules.package.read"
MANAGE = "rules.override.manage"

router = APIRouter(tags=["rules"])
_rules = RulesService()
_P, _D, _V, _O = PACKAGE.c, PARAM_DEF.c, PARAM_VALUE.c, PARAM_OVERRIDE.c

PACKAGES = KeysetQuery(
    SortSpec({"installed_at": _P.installed_at, "code": _P.code, "seq": _P.seq}, id=_P.id, default="-installed_at"),
    FilterSpec({"code": choice(_P.code, str), "status": choice(_P.status, PackageStatus)}),
)
PARAMS = KeysetQuery(
    SortSpec({"key": _D.key}, id=_D.key, default="key"),
    FilterSpec({"domain": choice(_D.domain, str), "package_code": choice(_D.package_code, str)}),
)
OFFICIAL = KeysetQuery(
    SortSpec({"effective_from": _V.effective_from, "qualifier": _V.qualifier}, id=_V.id, default="qualifier"),
    FilterSpec(
        {
            "qualifier": choice(_V.qualifier, str),
            "confidence": choice(_V.confidence, Confidence),
            "effective_from": ranged(_V.effective_from, IsoDate),
        }
    ),
)
OVERRIDES = KeysetQuery(
    SortSpec({"created_at": _O.created_at, "key": _O.key}, id=_O.id, default="-created_at"),
    FilterSpec(
        {
            "company_id": choice(_O.company_id, UUID, nullable=True),
            "key": choice(_O.key, str),
            "status": choice(_O.status, OverrideStatus),
            "scope_level": choice(_O.scope_level, ScopeLevel),
        }
    ),
)
_SCOPED_OVERRIDES = ScopedQuery(READ, ScopeColumns(company_id=_O.company_id))

ParamKey = Annotated[str, Path(max_length=200)]


@router.get("/rules/packages", operation_id="rules_package_list")
@hk_route(permission=READ, tx=TxMode.READ)
async def list_packages(uow: Uow, req: Annotated[ListRequest, Depends(PACKAGES.request)]) -> Page[RulePackageOut]:
    """Installed packages of legal rules, with the result of their signed tests on the running software."""
    return await PACKAGES.page(uow, _rules.list_packages(), req, RulePackageOut.from_row)


@router.get("/rules/packages/{id}", operation_id="rules_package_get")
@hk_route(permission=READ, tx=TxMode.READ)
async def get_package(uow: Uow, id: UUID) -> RulePackageOut:
    """One package."""
    return await _rules.package(uow, id)


@router.get("/rules/packages/{id}/diff", operation_id="rules_package_diff")
@hk_route(permission=READ, tx=TxMode.READ)
async def diff_package(uow: Uow, id: UUID, against: Annotated[UUID | None, Query()] = None) -> PackageDiffOut:
    """What a package changed, value by value, against another version or the one that was in force before it."""
    return await _rules.diff(uow, id, against)


@router.get("/rules/defs", operation_id="rules_param_list")
@hk_route(permission=READ, tx=TxMode.READ)
async def list_params(uow: Uow, req: Annotated[ListRequest, Depends(PARAMS.request)]) -> Page[RuleParamOut]:
    """Every parameter this software reads from rules packages."""
    return await PARAMS.page(uow, _rules.list_params(), req, RuleParamOut.from_row)


@router.get("/rules/params/{key}", operation_id="rules_param_get")
@hk_route(permission=READ, tx=TxMode.READ)
async def get_param(uow: Uow, key: ParamKey) -> RuleParamOut:
    """Type, unit and override policy of one parameter."""
    return await _rules.param(uow, key)


@router.get("/rules/params/{key}/values", operation_id="rules_param_value_list")
@hk_route(permission=READ, tx=TxMode.READ)
async def list_param_values(
    uow: Uow, key: ParamKey, req: Annotated[ListRequest, Depends(OFFICIAL.request)]
) -> Page[OfficialValueOut]:
    """Official values of a parameter in the active package, with their sources."""
    await _rules.param(uow, key)
    return await OFFICIAL.page(uow, _rules.list_official_values(key), req, OfficialValueOut.from_row)


@router.get("/rules/values", operation_id="rules_value_get")
@hk_route(permission=READ, tx=TxMode.READ)
async def get_value(
    uow: Uow,
    key: Annotated[str, Query(max_length=200)],
    on: Annotated[IsoDate, Query(description="Business date, YYYY-MM-DD.")],
    qualifier: Annotated[str, Query(max_length=120)] = "",
    company_id: Annotated[UUID | None, Query()] = None,
    workshop_id: Annotated[UUID | None, Query(description="Needs company_id.")] = None,
) -> EffectiveValueOut:
    """The value in force on a day: an override of the workshop, company or business, else the official value."""
    if workshop_id is not None and company_id is None:
        raise ProblemError(
            ErrorCode.VALIDATION_FAILED,
            errors=[FieldError(pointer="/query/company_id", code=ErrorCode.VALIDATION_FAILED)],
        )
    if company_id is not None:
        await current_authorizer().require(uow, READ, ScopeRef(company_id=company_id))
    return await _rules.effective(uow, key, on, qualifier=qualifier, scope=RuleScope(company_id, workshop_id))


@router.get("/rules/overrides", operation_id="rules_override_list")
@hk_route(permission=READ, tx=TxMode.READ)
async def list_overrides(uow: Uow, req: Annotated[ListRequest, Depends(OVERRIDES.request)]) -> Page[OverrideOut]:
    """Overrides of this business: active, waiting for approval and revoked."""
    stmt = await _SCOPED_OVERRIDES.apply(uow, _rules.list_overrides(uow))
    return await OVERRIDES.page(uow, stmt, req, OverrideOut.from_row)


@router.post("/rules/overrides", operation_id="rules_override_create", status_code=status.HTTP_201_CREATED)
@hk_route(permission=MANAGE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def create_override(uow: Uow, body: OverrideIn) -> OverrideOut:
    """Override a parameter. Legal floors, ceilings and collective agreements wait for a second member (`pending`)."""
    return await _rules.create_override(uow, body)


@router.post("/rules/overrides/{id}/approve", operation_id="rules_override_approve")
@hk_route(permission=MANAGE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def approve_override(uow: Uow, id: UUID) -> OverrideOut:
    """Approve an override another member proposed. It is checked again against the rules of today."""
    return await _rules.approve_override(uow, id)


@router.post("/rules/overrides/{id}/revoke", operation_id="rules_override_revoke")
@hk_route(permission=MANAGE, tx=TxMode.WRITE, idempotency=Idem.REQUIRED)
async def revoke_override(uow: Uow, id: UUID, body: RevokeIn) -> OverrideOut:
    """End an override, or withdraw one that waits for approval."""
    return await _rules.revoke_override(uow, id, body.reason)


@router.get("/rules/snapshots/{id}", operation_id="rules_snapshot_get")
@hk_route(permission=READ, tx=TxMode.READ)
async def get_snapshot(uow: Uow, id: UUID) -> SnapshotOut:
    """The rules a calculation read, exactly as they were."""
    return await _rules.snapshot_by_id(uow, id)
