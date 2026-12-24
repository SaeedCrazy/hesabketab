"""دسترسی به دادهٔ تنظیمات: کاتالوگ، مقدارهای ذخیره‌شده، سقف پلتفرم و تاریخچه."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, RowMapping, Select, Text, Uuid, and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from hesabketab.core.domain.settings import Level, SettingDefinition, SettingScope, StoredSetting
from hesabketab.core.infra.audit import scope_clause
from hesabketab.core.infra.tables_settings import (
    BRANCH_REF,
    COMPANY_REF,
    SETTING_DEF,
    SETTING_HISTORY,
    SETTING_VALUE,
)
from hesabketab.kernel.db.fn import DbFn, call_one
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.kernel.http.authorizer import ScopeFilter
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = ["SETTING_EFFECTIVE", "SettingsRepository"]

# نتیجه هر نوع JSON است (عدد، متن، شیء)؛ `dict` فقط نوع ستون jsonb را اعلام می‌کند
SETTING_EFFECTIVE = DbFn(
    "core.setting_effective",
    {"p_key": Text(), "p_company_id": Uuid(), "p_branch_id": Uuid(), "p_user_id": Uuid()},
    returns=dict,
)

_V = SETTING_VALUE.c


def _definition(row: RowMapping) -> SettingDefinition:
    values = dict(row)
    enum_values = values.pop("enum_values")
    levels = values.pop("allowed_levels")
    deprecated_at = values.pop("deprecated_at")
    return SettingDefinition(
        **values,
        enum_values=tuple(enum_values) if enum_values is not None else None,
        allowed_levels=frozenset(map(Level, levels)),
        is_deprecated=deprecated_at is not None,
    )


def _stored(row: RowMapping) -> StoredSetting:
    scope = SettingScope(Level(row["level"]), row["company_id"], row["branch_id"], row["user_id"])
    return StoredSetting(row["id"], row["setting_key"], scope, row["value"], row["row_version"])


def _at(scope: SettingScope) -> ColumnElement[bool]:
    return and_(
        _V.level == scope.level.value,
        _V.company_id.is_not_distinct_from(scope.company_id),
        _V.branch_id.is_not_distinct_from(scope.branch_id),
        _V.user_id.is_not_distinct_from(scope.user_id),
    )


class SettingsRepository:
    async def definitions(self, uow: UnitOfWork) -> list[SettingDefinition]:
        rows = await uow.session.execute(select(SETTING_DEF).order_by(SETTING_DEF.c.key))
        return [_definition(row) for row in rows.mappings()]

    async def definition(self, uow: UnitOfWork, key: str) -> SettingDefinition | None:
        row = (await uow.session.execute(select(SETTING_DEF).where(SETTING_DEF.c.key == key))).mappings().one_or_none()
        return None if row is None else _definition(row)

    async def caps(self, uow: UnitOfWork) -> dict[str, int]:
        """سقف جاری پلتفرم برای هر تنظیمی که سقف دارد."""
        cap = func.core.setting_platform_cap(SETTING_DEF.c.platform_cap_key)
        stmt = select(SETTING_DEF.c.key, cap).where(SETTING_DEF.c.platform_cap_key.is_not(None))
        return {key: int(value) for key, value in await uow.session.execute(stmt) if value is not None}

    async def effective(
        self, uow: UnitOfWork, key: str, *, company_id: UUID | None, branch_id: UUID | None, user_id: UUID | None
    ) -> Any:
        return await call_one(
            uow, SETTING_EFFECTIVE, p_key=key, p_company_id=company_id, p_branch_id=branch_id, p_user_id=user_id
        )

    async def stored(
        self,
        uow: UnitOfWork,
        *,
        keys: Iterable[str] | None = None,
        company_id: UUID | None = None,
        branch_id: UUID | None = None,
        user_id: UUID | None = None,
    ) -> list[StoredSetting]:
        """مقدارهای مسیر ارث همین دامنه: مستأجر، شرکت، شعبه و کاربر."""
        path = or_(
            _V.level == Level.TENANT.value,
            and_(_V.level == Level.COMPANY.value, _V.company_id == company_id),
            and_(_V.level == Level.BRANCH.value, _V.branch_id == branch_id),
            and_(_V.level == Level.USER.value, _V.user_id == user_id),
        )
        stmt = select(SETTING_VALUE).where(path)
        if keys is not None:
            stmt = stmt.where(_V.setting_key.in_(list(keys)))
        return [_stored(row) for row in (await uow.session.execute(stmt)).mappings()]

    async def every(self, uow: UnitOfWork, key: str) -> list[StoredSetting]:
        """همهٔ مقدارهای یک تنظیم در همهٔ دامنه‌ها، جز سطح کاربر."""
        stmt = select(SETTING_VALUE).where(_V.setting_key == key, _V.level != Level.USER.value)
        return [_stored(row) for row in (await uow.session.execute(stmt)).mappings()]

    async def find(self, uow: UnitOfWork, key: str, scope: SettingScope) -> StoredSetting | None:
        stmt = select(SETTING_VALUE).where(_V.setting_key == key, _at(scope))
        row = (await uow.session.execute(stmt)).mappings().one_or_none()
        return None if row is None else _stored(row)

    async def insert(self, uow: UnitOfWork, key: str, scope: SettingScope, value: Any) -> StoredSetting:
        """مقدار تازهٔ این سطح؛ نسخه‌اش را پایگاه داده پس از آخرین نسخهٔ تاریخچه می‌گذارد.

        اگر درخواست هم‌زمانی زودتر گذاشته باشد نسخهٔ فراخوان کهنه است.
        """
        stmt = (
            insert(SETTING_VALUE)
            .values(
                tenant_id=uow.tenant_id,
                setting_key=key,
                level=scope.level.value,
                company_id=scope.company_id,
                branch_id=scope.branch_id,
                user_id=scope.user_id,
                value=value,
                updated_by=uow.ctx.principal.user_id,
            )
            .on_conflict_do_nothing()
            .returning(*SETTING_VALUE.c)
        )
        row = (await uow.session.execute(stmt)).mappings().one_or_none()
        if row is None:
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)
        return _stored(row)

    async def update(self, uow: UnitOfWork, stored: StoredSetting, value: Any, expected_version: int) -> StoredSetting:
        values: Mapping[str, Any] = {"value": value, "updated_by": uow.ctx.principal.user_id}
        return _stored(
            await update_versioned(uow, SETTING_VALUE, id=stored.id, expected_version=expected_version, values=values)
        )

    async def delete(self, uow: UnitOfWork, stored: StoredSetting, expected_version: int) -> None:
        stmt = (
            delete(SETTING_VALUE)
            .where(_V.id == stored.id, _V.row_version == expected_version)
            .returning(SETTING_VALUE.c.id)
        )
        if await uow.session.scalar(stmt) is None:
            raise ProblemError(ErrorCode.CONCURRENCY_STALE)

    def history(self, key: str, scopes: Iterable[ScopeFilter]) -> Select[Any]:
        """تاریخچهٔ یک تنظیم در اشتراک دامنه‌های مجاز؛ انتخاب شخصی کاربران در آن نیست."""
        columns = SETTING_HISTORY.c
        return select(SETTING_HISTORY).where(
            columns.setting_key == key,
            columns.level != Level.USER.value,
            *(scope_clause(scope, company_id=columns.company_id, branch_id=columns.branch_id) for scope in scopes),
        )

    async def scope_exists(self, uow: UnitOfWork, company_id: UUID | None, branch_id: UUID | None) -> bool:
        """آیا این شرکت (و شعبهٔ همان شرکت) در مستأجر جاری هست؟"""
        if branch_id is not None:
            stmt = select(BRANCH_REF.c.id).where(BRANCH_REF.c.id == branch_id, BRANCH_REF.c.company_id == company_id)
        elif company_id is not None:
            stmt = select(COMPANY_REF.c.id).where(COMPANY_REF.c.id == company_id)
        else:
            return True
        return await uow.session.scalar(stmt) is not None
