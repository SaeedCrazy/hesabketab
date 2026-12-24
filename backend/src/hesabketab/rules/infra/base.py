"""خواندن تعریف، بستهٔ فعال، مقدار رسمی و جایگزین‌ها؛ با نشست مستأجر (ارزیاب) یا اتصال نصب‌کننده."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, RowMapping, Select, and_, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.rules.domain.evaluation import Override, PackageRef, ParamDef, ParamValue, RuleData
from hesabketab.rules.infra.tables_base import (
    CALC_SNAPSHOT,
    GOLDEN_RUN,
    PACKAGE,
    PARAM_DEF,
    PARAM_OVERRIDE,
    PARAM_VALUE,
)

__all__ = ["RulesRepository", "definition_of", "load_definitions", "load_package_values", "load_values"]

type Reader = AsyncSession | AsyncConnection

_D, _P, _V, _O, _R = PARAM_DEF.c, PACKAGE.c, PARAM_VALUE.c, PARAM_OVERRIDE.c, GOLDEN_RUN.c
_DEFINITION = (
    _D.key,
    _D.package_code,
    _D.value_type,
    _D.unit,
    _D.enum_values,
    _D.qualifier_kind,
    _D.override_policy,
    _D.override_levels,
    _D.value_fields,
)
_VALUE = (
    _V.id,
    _V.package_id,
    _V.key,
    _V.qualifier,
    _V.effective_from,
    _V.effective_to,
    _V.value,
    _V.confidence,
    _V.source_ref,
)
_OVERRIDE = (
    _O.id,
    _O.scope_level,
    _O.company_id,
    _O.workshop_ref.label("workshop_id"),
    _O.key,
    _O.qualifier,
    _O.effective_from,
    _O.effective_to,
    _O.value,
    _O.basis_kind,
    _O.basis_ref,
)


def definition_of(row: Mapping[Any, Any]) -> ParamDef:
    return ParamDef(
        key=row["key"],
        package_code=row["package_code"],
        value_type=row["value_type"],
        unit=row["unit"],
        enum_values=tuple(row["enum_values"]) if row["enum_values"] is not None else None,
        qualifier_kind=row["qualifier_kind"],
        override_policy=row["override_policy"],
        override_levels=frozenset(row["override_levels"]),
        value_fields=row["value_fields"],
    )


def _overlaps(columns: Any, first: date, last: date) -> ColumnElement[bool]:
    return and_(columns.effective_from <= last, or_(columns.effective_to.is_(None), columns.effective_to > first))


async def load_definitions(reader: Reader, data: RuleData, keys: Collection[str]) -> None:
    """تعریف کلیدها و بستهٔ فعال کدهایشان. بسته‌ای که یک بار خوانده شد تا پایان همین `data` همان می‌ماند: دو کلید یک محاسبه
    هرگز از دو نسخهٔ یک بسته نمی‌آیند."""
    if missing := set(keys) - data.defs.keys():
        rows = (await reader.execute(select(*_DEFINITION).where(_D.key.in_(missing)))).mappings()
        data.defs.update({row["key"]: definition_of(row) for row in rows})
        data.undefined |= missing - data.defs.keys()
    codes = {data.defs[key].package_code for key in keys if key in data.defs} - data.packages.keys()
    if codes:
        columns = (_P.id, _P.code, _P.version, _P.seq, _P.covers_from, _P.covers_to)
        active = (await reader.execute(select(*columns).where(_P.code.in_(codes), _P.status == "active"))).mappings()
        found = {row["code"]: PackageRef(**row) for row in active}
        data.packages.update({code: found.get(code) for code in codes})


async def load_values(
    reader: Reader,
    data: RuleData,
    keys: Collection[str],
    *,
    qualifier: str | None = None,
    first: date = date.min,
    last: date = date.max,
    tenant_id: UUID | None = None,
) -> None:
    """مقدارهای رسمی بسته‌های فعال و، برای یک مستأجر، جایگزین‌های فعالش در `[first, last]`."""
    known = [key for key in keys if key in data.defs]
    packages = {p.id for key in known if (p := data.packages[data.defs[key].package_code]) is not None}
    values: Iterable[ParamValue] = ()
    if packages:
        stmt = select(*_VALUE).where(_V.package_id.in_(packages), _V.key.in_(known), _overlaps(_V, first, last))
        rows = await reader.execute(stmt.where(_V.qualifier == qualifier if qualifier is not None else true()))
        values = [ParamValue(**row) for row in rows.mappings()]
    overrides: Iterable[Override] = ()
    replaceable = [key for key in known if data.defs[key].override_policy != "none"]
    if tenant_id is not None and replaceable:
        stmt = select(*_OVERRIDE).where(
            _O.tenant_id == tenant_id, _O.status == "active", _O.key.in_(replaceable), _overlaps(_O, first, last)
        )
        rows = await reader.execute(stmt.where(_O.qualifier == qualifier if qualifier is not None else true()))
        overrides = [Override(**row) for row in rows.mappings()]
    data.add(values, overrides)
    for key in known:
        data.loaded(key, qualifier, first, last)


async def load_package_values(reader: Reader, data: RuleData, package: PackageRef) -> None:
    """همهٔ مقدارهای یک بسته، فعال یا نه، به‌جای بستهٔ فعال همان کد؛ برای آزمون طلایی."""
    data.packages[package.code] = package
    rows = await reader.execute(select(*_VALUE).where(_V.package_id == package.id))
    data.add(ParamValue(**row) for row in rows.mappings())
    for definition in data.defs.values():
        if definition.package_code == package.code:
            data.loaded(definition.key)


class RulesRepository:
    """جایگزین‌ها، snapshot و فهرست‌ها در نشست مستأجر."""

    def packages(self, engine_version: str) -> Select[Any]:
        """بسته‌های نصب‌شده با نتیجهٔ آخرین آزمون طلایی روی همین نسخهٔ موتور."""
        run = (
            select(_R.outcome, _R.finished_at)
            .where(_R.package_id == _P.id, _R.engine_version == engine_version)
            .order_by(_R.finished_at.desc())
            .limit(1)
            .lateral("run")
        )
        return select(
            *(c for c in _P if c.name not in {"payload_sha256", "hksb_sha256"}),
            func.encode(_P.payload_sha256, "hex").label("payload_sha256"),
            run.c.outcome.label("golden_outcome"),
            run.c.finished_at.label("golden_ran_at"),
        ).select_from(PACKAGE.outerjoin(run, true()))

    def definitions(self) -> Select[Any]:
        return select(*_DEFINITION, _D.domain, _D.description_key, (_D.deprecated_at.is_not(None)).label("deprecated"))

    def official_values(self, key: str) -> Select[Any]:
        """مقدارهای بستهٔ فعال یک کلید؛ بی بستهٔ فعال، هیچ."""
        columns = (*_VALUE, _V.approved_on, _V.source_url, _V.verified_official, _V.note_fa)
        joined = PARAM_VALUE.join(PACKAGE, and_(_P.id == _V.package_id, _P.status == "active"))
        return select(*columns).select_from(joined).where(_V.key == key)

    async def values_of(self, uow: UnitOfWork, package_id: UUID) -> list[ParamValue]:
        rows = await uow.session.execute(select(*_VALUE).where(_V.package_id == package_id))
        return [ParamValue(**row) for row in rows.mappings()]

    async def package(self, uow: UnitOfWork, package_id: UUID, engine_version: str) -> RowMapping | None:
        stmt = self.packages(engine_version).where(_P.id == package_id)
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def previous(self, uow: UnitOfWork, code: str, seq: int) -> UUID | None:
        """آخرین نسخهٔ پیش از این که زمانی فعال بوده است."""
        stmt = select(_P.id).where(_P.code == code, _P.seq < seq, _P.activated_at.is_not(None))
        return (await uow.session.execute(stmt.order_by(_P.seq.desc()).limit(1))).scalar_one_or_none()

    # ------------------------------------------------------------ جایگزین‌ها

    def overrides(self, tenant_id: UUID) -> Select[Any]:
        return select(PARAM_OVERRIDE).where(_O.tenant_id == tenant_id)

    async def override(self, uow: UnitOfWork, override_id: UUID, *, lock: bool = False) -> RowMapping | None:
        stmt = self.overrides(uow.tenant_id).where(_O.id == override_id)
        if lock:
            stmt = stmt.with_for_update()
        return (await uow.session.execute(stmt)).mappings().one_or_none()

    async def insert_override(self, uow: UnitOfWork, values: dict[str, Any]) -> RowMapping:
        stmt = insert(PARAM_OVERRIDE).values(tenant_id=uow.tenant_id, **values).returning(PARAM_OVERRIDE)
        return (await uow.session.execute(stmt)).mappings().one()

    async def set_override(self, uow: UnitOfWork, override_id: UUID, values: dict[str, Any]) -> RowMapping:
        stmt = update(PARAM_OVERRIDE).where(_O.tenant_id == uow.tenant_id, _O.id == override_id).values(**values)
        return (await uow.session.execute(stmt.returning(PARAM_OVERRIDE))).mappings().one()

    # ------------------------------------------------------------ snapshot

    async def insert_snapshot(self, uow: UnitOfWork, values: dict[str, Any]) -> UUID:
        """ردیف تازه یا ردیف موجود با همان محتوا.

        همیشه اول درج: تریگر، فعال بودن بسته و جایگزین را حتی برای محتوای تکراری می‌سنجد. ردیف موجود از روی همان
        ورودی‌هایی پیدا می‌شود که hash از آن‌ها ساخته شده است.
        """
        stmt = insert(CALC_SNAPSHOT).values(tenant_id=uow.tenant_id, content={}, **values)
        stmt = stmt.on_conflict_do_nothing(index_elements=["tenant_id", "content_sha256"])
        created: UUID | None = (await uow.session.execute(stmt.returning(CALC_SNAPSHOT.c.id))).scalar_one_or_none()
        if created is not None:
            return created
        same = [CALC_SNAPSHOT.c[name].is_not_distinct_from(value) for name, value in values.items()]
        found = select(CALC_SNAPSHOT.c.id).where(CALC_SNAPSHOT.c.tenant_id == uow.tenant_id, *same)
        same_content: UUID = (await uow.session.execute(found)).scalar_one()
        return same_content

    async def snapshot(self, uow: UnitOfWork, snapshot_id: UUID) -> RowMapping | None:
        c = CALC_SNAPSHOT.c
        stmt = select(CALC_SNAPSHOT).where(c.tenant_id == uow.tenant_id, c.id == snapshot_id)
        return (await uow.session.execute(stmt)).mappings().one_or_none()
