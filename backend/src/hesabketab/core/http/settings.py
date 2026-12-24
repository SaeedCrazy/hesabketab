"""مسیرهای تنظیمات (۰۲ §۷): کاتالوگ، مقدار مؤثر با منبع، نوشتن، تاریخچه و تنظیم شخصی."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Path, Query, status
from pydantic import AwareDatetime

from hesabketab.core.api.settings import (
    Level,
    SettingDefinitionsOut,
    SettingHistoryOut,
    SettingIn,
    SettingLevel,
    SettingLevelOut,
    SettingOut,
    SettingScope,
    SettingsOut,
    SettingsService,
    UserSettingIn,
)
from hesabketab.core.infra.tables_settings import SETTING_HISTORY
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.etag import ETAG_RE, IfMatch
from hesabketab.kernel.http.listing import FilterSpec, KeysetQuery, ListRequest, SortSpec, choice, ranged
from hesabketab.kernel.http.page import Page
from hesabketab.kernel.http.route import Uow, hk_route

__all__ = ["router"]

router = APIRouter(tags=["core"])
_settings = SettingsService()
_H = SETTING_HISTORY.c

Key = Annotated[str, Path(max_length=120, pattern=r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")]
CompanyId = Annotated[UUID | None, Query(description="Company whose value applies.")]
BranchId = Annotated[UUID | None, Query(description="Branch of that company whose value applies.")]


async def _version_before(
    if_match: Annotated[
        str | None,
        Header(
            alias="If-Match",
            description='ETag of the value you replace: `"<row_version>"`. Another version: 412.',
            json_schema_extra={"examples": ['"3"']},
        ),
    ] = None,
    if_none_match: Annotated[
        str | None,
        Header(
            alias="If-None-Match",
            description="`*` when this level has no value yet; 412 when it has one. Neither header: 428.",
            json_schema_extra={"examples": ["*"]},
        ),
    ] = None,
) -> int | None:
    """نسخه‌ای که PUT جایش را می‌گیرد، یا None برای نخستین مقدار (RFC 9110 §13.1.2)."""
    match (if_match or "").strip(), (if_none_match or "").strip():
        case "", "":
            raise ProblemError(ErrorCode.CONCURRENCY_PRECONDITION_REQUIRED)
        case "", "*":
            return None
        case version, "" if known := ETAG_RE.fullmatch(version):
            return int(known[1])
    raise ProblemError(ErrorCode.CONCURRENCY_STALE)


VersionBefore = Annotated[int | None, Depends(_version_before)]

HISTORY = KeysetQuery(
    SortSpec({"changed_at": _H.changed_at}, id=_H.id, default="-changed_at"),
    FilterSpec(
        {
            "level": choice(_H.level, SettingLevel),
            "company_id": choice(_H.company_id, UUID, nullable=True),
            "branch_id": choice(_H.branch_id, UUID, nullable=True),
            "changed_by": choice(_H.changed_by, UUID, nullable=True),
            "changed_at": ranged(_H.changed_at, AwareDatetime),
        }
    ),
)


@router.get("/core/settings/definitions", operation_id="core_setting_definition_list")
@hk_route(permission="core.setting.read", tx=TxMode.READ)
async def list_definitions(uow: Uow) -> SettingDefinitionsOut:
    """Every setting of the system with its type, limits and the levels it can be set at."""
    return await _settings.definitions(uow)


@router.get("/core/settings", operation_id="core_setting_list")
@hk_route(permission="core.setting.read", tx=TxMode.READ)
async def list_settings(uow: Uow, company_id: CompanyId = None, branch_id: BranchId = None) -> SettingsOut:
    """The value in effect for this company and branch, where it comes from, and what is stored at each level."""
    return await _settings.listing(uow, company_id=company_id, branch_id=branch_id)


@router.put("/core/settings/{key}", operation_id="core_setting_update")
@hk_route(permission=None, tx=TxMode.WRITE)
async def put_setting(uow: Uow, key: Key, body: SettingIn, expected_version: VersionBefore) -> SettingLevelOut:
    """Set the value at one level. The definition names the permission it needs (`write_permission`)."""
    return await _settings.put(uow, key, body, expected_version)


@router.delete("/core/settings/{key}", operation_id="core_setting_delete", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission=None, tx=TxMode.WRITE)
async def delete_setting(
    uow: Uow,
    key: Key,
    expected_version: IfMatch,
    level: Annotated[SettingLevel, Query(description="Level whose value is removed.")],
    company_id: CompanyId = None,
    branch_id: BranchId = None,
) -> None:
    """Remove the value of one level; the value of the level above applies again."""
    await _settings.remove(uow, key, SettingScope(Level(level), company_id, branch_id), expected_version)


@router.get("/core/settings/{key}/history", operation_id="core_setting_history_list")
@hk_route(permission="core.setting.read", tx=TxMode.READ)
async def list_history(
    uow: Uow, key: Key, req: Annotated[ListRequest, Depends(HISTORY.request)]
) -> Page[SettingHistoryOut]:
    """Who changed this setting, when, and from what. Personal choices of users are not listed."""
    stmt, render = await _settings.history(uow, key)
    return await HISTORY.page(uow, stmt, req, render)


@router.get("/me/settings/{key}", operation_id="core_my_setting_get")
@hk_route(permission="core.setting.self", tx=TxMode.READ)
async def get_own_setting(uow: Uow, key: Key, company_id: CompanyId = None) -> SettingOut:
    """Your own choice and the value in effect for you."""
    return await _settings.own(uow, key, company_id=company_id)


@router.put("/me/settings/{key}", operation_id="core_my_setting_update")
@hk_route(permission="core.setting.self", tx=TxMode.WRITE)
async def put_own_setting(uow: Uow, key: Key, body: UserSettingIn, expected_version: VersionBefore) -> SettingLevelOut:
    """Set your own choice. It changes nothing for anyone else."""
    return await _settings.put_own(uow, key, body, expected_version)


@router.delete("/me/settings/{key}", operation_id="core_my_setting_delete", status_code=status.HTTP_204_NO_CONTENT)
@hk_route(permission="core.setting.self", tx=TxMode.WRITE)
async def delete_own_setting(uow: Uow, key: Key, expected_version: IfMatch) -> None:
    """Remove your own choice; the value of your organisation applies again."""
    await _settings.remove_own(uow, key, expected_version)
