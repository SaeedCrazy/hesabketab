"""دسترسی به کلیدهای نگاشت و قاعده‌های شرکت. حل نگاشت و سنجش شکاف فقط با توابع پایگاه داده است."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Date,
    RowMapping,
    Select,
    Text,
    Uuid,
    and_,
    any_,
    cast,
    delete,
    func,
    insert,
    or_,
    select,
    type_coerce,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

from hesabketab.kernel.db.fn import DbFn, call_many
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.ledger.infra.tables_master import (
    ACCOUNT,
    COA_TEMPLATE_ACCOUNT,
    COA_TEMPLATE_POSTING_RULE,
    DIMENSION_TYPE,
    DIMENSION_VALUE,
    FISCAL_YEAR,
    POSTING_KEY,
    POSTING_RULE,
)

__all__ = ["GapRow", "MappingRepository", "ResolvedAccount"]


@dataclass(frozen=True, slots=True)
class ResolvedAccount:
    """حسابی که یک کلید در یک تاریخ و با یک دسته ویژگی به آن می‌رسد."""

    rule_id: UUID
    account_id: UUID
    dimension_defaults: dict[str, Any]


@dataclass(frozen=True, slots=True)
class GapRow:
    """یک شکاف نگاشت پیش‌فرض (D-L30)."""

    posting_key: str
    owner_module: str
    problem: str
    detail: str


RESOLVE_ACCOUNT = DbFn(
    "ledger.resolve_account",
    {"p_company_id": Uuid(), "p_key": Text(), "p_date": Date(), "p_attrs": JSONB()},
    returns=ResolvedAccount,
    many=True,
)
MAPPING_GAPS = DbFn(
    "ledger.mapping_gaps",
    {"p_company_id": Uuid(), "p_on": Date(), "p_keys": ARRAY(Text), "p_modules": ARRAY(Text)},
    returns=GapRow,
    many=True,
)

BRANCHES_OF_COMPANY = DbFn(
    "ledger.branches_of_company", {"p_company_id": Uuid(), "p_branch_ids": ARRAY(Uuid)}, returns=UUID, many=True
)

_K = POSTING_KEY.c
_R = POSTING_RULE.c
_A = ACCOUNT.c


class MappingRepository:
    async def resolve(
        self, uow: UnitOfWork, company_id: UUID, key: str, on: date, attributes: Mapping[str, str]
    ) -> ResolvedAccount:
        found = await call_many(
            uow, RESOLVE_ACCOUNT, p_company_id=company_id, p_key=key, p_date=on, p_attrs=dict(attributes)
        )
        return found[0]  # تابع یا یک ردیف می‌دهد یا خطا

    async def gaps(
        self,
        uow: UnitOfWork,
        company_id: UUID,
        on: date,
        *,
        keys: Collection[str] | None = None,
        modules: Collection[str] | None = None,
    ) -> list[GapRow]:
        return await call_many(
            uow,
            MAPPING_GAPS,
            p_company_id=company_id,
            p_on=on,
            p_keys=None if keys is None else sorted(set(keys)),
            p_modules=None if modules is None else sorted(set(modules)),
        )

    async def reference_date(self, uow: UnitOfWork, company_id: UUID, today: date) -> date:
        """روزی که نگاشت از آن به بعد باید کامل باشد: امروز، یا آغاز قدیمی‌ترین سالی که هنوز سند می‌گیرد.

        همان روزی که تریگر `mapping_required_verify` می‌سنجد. با «امروز»، شکاف ماه‌های پیشین سال باز دیده نمی‌شد و صفحه
        «آماده» می‌گفت، ولی سند عقب‌افتادهٔ همان ماه رد می‌شد.
        """
        years = FISCAL_YEAR.c
        stmt = select(func.min(years.start_date)).where(
            years.company_id == company_id, years.status.in_(("open", "closing"))
        )
        first: date | None = await uow.session.scalar(stmt)
        return today if first is None else min(first, today)

    # ------------------------------------------------------------ کلید

    def keys(self) -> Select[Any]:
        return select(POSTING_KEY)

    async def key(self, uow: UnitOfWork, key: str) -> RowMapping | None:
        return (await uow.session.execute(select(POSTING_KEY).where(_K.key == key))).mappings().one_or_none()

    async def unknown_keys(self, uow: UnitOfWork, keys: Collection[str]) -> list[str]:
        known = set((await uow.session.execute(select(_K.key).where(_K.key.in_(keys)))).scalars())
        return sorted(set(keys) - known)

    async def modules(self, uow: UnitOfWork) -> set[str]:
        """ماژول‌هایی که دست‌کم یک کلید نگاشت دارند."""
        return set((await uow.session.execute(select(_K.owner_module).distinct())).scalars())

    async def suggested_accounts(
        self, uow: UnitOfWork, company_id: UUID, template: tuple[str, int], keys: Collection[str]
    ) -> dict[str, tuple[UUID, str, str]]:
        """حساب پیشنهادی قالب برای هر کلید: (شناسه، کد، نام) حساب هم‌کد در همین شرکت، اگر امروز پذیرفته شود."""
        rule, account = COA_TEMPLATE_POSTING_RULE.c, COA_TEMPLATE_ACCOUNT.c
        same = and_(
            account.template_code == rule.template_code,
            account.template_version == rule.template_version,
            account.code == rule.account_code,
        )
        own = and_(_A.company_id == company_id, _A.code == rule.account_code, _A.is_active, _A.kind == "posting")
        expected = _K.expected_account_types
        fits = and_(_K.key == rule.posting_key, or_(expected == [], _A.account_type == any_(expected)))
        stmt = (
            select(rule.posting_key, _A.id, _A.code, _A.name)
            .select_from(
                COA_TEMPLATE_POSTING_RULE.join(COA_TEMPLATE_ACCOUNT, same).join(ACCOUNT, own).join(POSTING_KEY, fits)
            )
            .where(
                rule.template_code == template[0],
                rule.template_version == template[1],
                rule.conditions == {},
                rule.posting_key.in_(keys),
            )
            .order_by(rule.posting_key, rule.priority.desc())
        )
        return {row[0]: (row[1], row[2], row[3]) for row in await uow.session.execute(stmt)}

    # ------------------------------------------------------------ قاعده

    def rules(self, company_id: UUID) -> Select[Any]:
        """قاعده‌های یک شرکت با کد و نام حساب مقصد."""
        return (
            select(POSTING_RULE, _A.code.label("account_code"), _A.name.label("account_name"))
            .select_from(POSTING_RULE.join(ACCOUNT, _A.id == _R.account_id))
            .where(_R.company_id == company_id)
        )

    async def rule(self, uow: UnitOfWork, rule_id: UUID) -> RowMapping | None:
        stmt = (
            select(POSTING_RULE, _A.code.label("account_code"), _A.name.label("account_name"))
            .select_from(POSTING_RULE.join(ACCOUNT, _A.id == _R.account_id))
            .where(_R.id == rule_id)
        )
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def insert(self, uow: UnitOfWork, rows: Sequence[Mapping[str, Any]]) -> list[UUID]:
        own = [{"tenant_id": uow.tenant_id} | dict(row) for row in rows]
        return list((await uow.session.execute(insert(POSTING_RULE).returning(_R.id), own)).scalars())

    async def update(
        self, uow: UnitOfWork, rule_id: UUID, values: Mapping[str, Any], expected_version: int
    ) -> RowMapping:
        return await update_versioned(uow, POSTING_RULE, id=rule_id, expected_version=expected_version, values=values)

    async def delete(self, uow: UnitOfWork, rule_id: UUID, expected_version: int) -> bool:
        stmt = delete(POSTING_RULE).where(_R.id == rule_id, _R.row_version == expected_version).returning(_R.id)
        return await uow.session.scalar(stmt) is not None

    async def active_rules(self, uow: UnitOfWork, company_id: UUID) -> list[RowMapping]:
        stmt = self.rules(company_id).where(_R.is_active).order_by(_R.posting_key, _R.priority, _R.id)
        return list((await uow.session.execute(stmt)).mappings())

    async def accounts_by_code(self, uow: UnitOfWork, company_id: UUID, codes: Collection[str]) -> dict[str, UUID]:
        stmt = select(_A.code, _A.id).where(_A.company_id == company_id, _A.code.in_(codes))
        return {row[0]: row[1] for row in await uow.session.execute(stmt)}

    async def default_values(self, uow: UnitOfWork, value_ids: Collection[UUID]) -> dict[UUID, RowMapping]:
        """نوع، شرکت و وضعیت مقدار مؤثر هر پیش‌فرض: مقداری که ادغام شده با برنده‌اش در سند می‌نشیند (`effective_id`)."""
        chosen, value, kind = DIMENSION_VALUE.alias("chosen"), DIMENSION_VALUE.c, DIMENSION_TYPE.c
        effective = func.coalesce(chosen.c.merged_into_id, chosen.c.id)
        stmt = (
            select(
                chosen.c.id,
                value.id.label("effective_id"),
                kind.code,
                value.company_id,
                value.is_active,
                value.is_group,
            )
            .select_from(
                chosen.join(DIMENSION_VALUE, value.id == effective).join(
                    DIMENSION_TYPE, kind.id == value.dimension_type_id
                )
            )
            .where(chosen.c.id.in_(value_ids))
        )
        return {row["id"]: row for row in (await uow.session.execute(stmt)).mappings()}

    async def keys_defaulting_to(self, uow: UnitOfWork, value_id: UUID) -> list[str]:
        """کلیدهایی که قاعدهٔ فعالشان این مقدار بُعد یا مقداری ادغام‌شده در آن را پیش‌فرض می‌گذارد."""
        defaults = func.jsonb_each_text(_R.dimension_defaults).table_valued("key", "value").render_derived("defaults")
        value = DIMENSION_VALUE.c
        used = (
            select(value.id)
            .select_from(DIMENSION_VALUE.join(defaults, cast(defaults.c.value, Uuid) == value.id))
            .where(func.coalesce(value.merged_into_id, value.id) == value_id)
            .correlate(POSTING_RULE)
        )
        stmt = select(_R.posting_key).distinct().where(_R.is_active, used.exists())
        return sorted((await uow.session.execute(stmt)).scalars())

    async def keys_conditioned_on(self, uow: UnitOfWork, value_id: UUID) -> list[str]:
        """کلیدهایی که قاعدهٔ فعالشان فقط برای سندهای همین مقدار بُعد است (شرط `dim:<نوع>`)."""
        conditions = func.jsonb_each(_R.conditions).table_valued("key", "value").render_derived("conditions")
        names_it = conditions.c.key.like("dim:%") & type_coerce(conditions.c.value, JSONB).has_key(str(value_id))
        stmt = select(_R.posting_key).distinct().where(_R.is_active, select(1).where(names_it).exists())
        return sorted((await uow.session.execute(stmt)).scalars())

    async def branches(self, uow: UnitOfWork, company_id: UUID, branch_ids: Collection[UUID]) -> set[UUID]:
        """کدام‌یک شعبهٔ همین شرکت است؟"""
        return set(await call_many(uow, BRANCHES_OF_COMPANY, p_company_id=company_id, p_branch_ids=sorted(branch_ids)))
