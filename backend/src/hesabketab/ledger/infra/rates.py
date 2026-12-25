"""دسترسی به نوع نرخ و نرخ ارز."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import date
from typing import Any
from uuid import UUID

from sqlalchemy import (
    Date,
    Numeric,
    RowMapping,
    Select,
    Text,
    Uuid,
    any_,
    bindparam,
    column,
    func,
    insert,
    select,
    true,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as upsert

from hesabketab.kernel.db.fn import DbFn, call_many
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.db.versioned import update_versioned
from hesabketab.ledger.domain.rates import RatePoint
from hesabketab.ledger.infra.arrays import array_rows
from hesabketab.ledger.infra.tables_master import EXCHANGE_RATE, RATE_TYPE

__all__ = ["RateRepository"]

RATE_ON = DbFn(
    "ledger.rate_on",
    {"p_rate_type_id": Uuid(), "p_currency": Text(), "p_base": Text(), "p_date": Date()},
    returns=RatePoint,
    many=True,
)

_T = RATE_TYPE.c
_X = EXCHANGE_RATE.c
_KEY = ("rate_type_id", "currency", "base_currency", "rate_date")
_TYPES_BY_CODE = select(RATE_TYPE).where(_T.code == any_(bindparam("p_codes", type_=ARRAY(Text))))


def _latest_many() -> Any:
    asked = array_rows("asked", type_id=Uuid(), currency=Text())
    found = (
        func.ledger.rate_on(
            asked.c.type_id,
            asked.c.currency,
            bindparam("p_base", type_=Text()),
            bindparam("p_date", type_=Date()),
        )
        .table_valued(column("rate", Numeric()), column("rate_date", Date()))
        .lateral("found")
    )
    return select(asked.c.type_id, asked.c.currency, found.c.rate, found.c.rate_date).select_from(
        asked.join(found, true())
    )


_LATEST_MANY = _latest_many()


class RateRepository:
    def types(self) -> Select[Any]:
        return select(RATE_TYPE)

    async def type(self, uow: UnitOfWork, type_id: UUID) -> RowMapping | None:
        return (await uow.session.execute(self.types().where(_T.id == type_id))).mappings().one_or_none()

    async def type_by_code(self, uow: UnitOfWork, code: str) -> RowMapping | None:
        return (await uow.session.execute(self.types().where(_T.code == code))).mappings().one_or_none()

    async def types_by_code(self, uow: UnitOfWork, codes: Collection[str]) -> dict[str, RowMapping]:
        if not codes:
            return {}
        found = await uow.session.execute(_TYPES_BY_CODE, {"p_codes": sorted(codes)})
        return {row["code"]: row for row in found.mappings()}

    async def default_type(self, uow: UnitOfWork) -> RowMapping | None:
        return (await uow.session.execute(self.types().where(_T.is_default))).mappings().one_or_none()

    async def insert_type(self, uow: UnitOfWork, values: Mapping[str, Any]) -> RowMapping:
        stmt = insert(RATE_TYPE).values(tenant_id=uow.tenant_id, **values).returning(RATE_TYPE)
        return (await uow.session.execute(stmt)).mappings().one()

    async def update_type(
        self, uow: UnitOfWork, type_id: UUID, values: Mapping[str, Any], expected_version: int
    ) -> RowMapping:
        return await update_versioned(uow, RATE_TYPE, id=type_id, expected_version=expected_version, values=values)

    async def lock_types(self, uow: UnitOfWork) -> None:
        """نوع پیش‌فرض یکی است؛ دو نفر که هم‌زمان دو نوع را پیش‌فرض می‌کنند پشت سر هم انجام می‌شوند."""
        await self._lock(uow, "rate_type")

    async def lock_rates(self, uow: UnitOfWork) -> None:
        """نرخ‌ها را در هر لحظه یک نفر می‌نویسد: دو فهرست با ترتیب متفاوت بن‌بست نمی‌سازند و مقدار پیشینِ ممیزی درست است."""
        await self._lock(uow, "exchange_rate")

    @staticmethod
    async def _lock(uow: UnitOfWork, what: str) -> None:
        key = f"ledger.{what}:{uow.tenant_id}"
        await uow.session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))

    async def drop_default(self, uow: UnitOfWork) -> None:
        await uow.session.execute(update(RATE_TYPE).where(_T.is_default).values(is_default=False))

    async def latest(self, uow: UnitOfWork, type_id: UUID, currency: str, base: str, on: date) -> RatePoint | None:
        """آخرین نرخ همان روز یا پیش از آن، هرچقدر هم قدیمی باشد؛ کهنگی را سرویس می‌سنجد."""
        found = await call_many(uow, RATE_ON, p_rate_type_id=type_id, p_currency=currency, p_base=base, p_date=on)
        return found[0] if found else None

    async def latest_many(
        self, uow: UnitOfWork, asked: Collection[tuple[UUID, str]], base: str, on: date
    ) -> dict[tuple[UUID, str], RatePoint]:
        """همان `latest` برای چند (نوع، ارز) در یک پرسش؛ جفتی که هیچ نرخی ندارد در پاسخ نیست."""
        if not asked:
            return {}
        types, currencies = zip(*sorted(asked), strict=True)
        values = {"type_id": list(types), "currency": list(currencies), "p_base": base, "p_date": on}
        found = await uow.session.execute(_LATEST_MANY, values)
        return {(row[0], row[1]): RatePoint(row[2], row[3]) for row in found}

    def rates(self) -> Select[Any]:
        return select(EXCHANGE_RATE)

    async def existing(
        self, uow: UnitOfWork, keys: Sequence[tuple[UUID, str, str, date]]
    ) -> dict[tuple[Any, ...], Any]:
        """نرخ کنونی هر کلید، برای ممیزی مقدار پیشین."""
        columns = [_X[name] for name in _KEY]
        stmt = select(*columns, _X.rate).where(tuple_(*columns).in_(keys)).with_for_update()
        return {tuple(row[:4]): row[4] for row in await uow.session.execute(stmt)}

    async def rate(self, uow: UnitOfWork, key: tuple[UUID, str, str, date]) -> RowMapping:
        stmt = self.rates().where(*(_X[name] == value for name, value in zip(_KEY, key, strict=True)))
        return (await uow.session.execute(stmt)).mappings().one()

    async def upsert(self, uow: UnitOfWork, rows: Sequence[Mapping[str, Any]]) -> None:
        """یک نرخ برای هر روز: نرخ تازهٔ همان روز جای قبلی را می‌گیرد؛ اسناد گذشته نرخ خود را در سطر دارند."""
        stmt = upsert(EXCHANGE_RATE)
        stmt = stmt.on_conflict_do_update(
            index_elements=["tenant_id", *_KEY],
            set_={name: stmt.excluded[name] for name in ("rate", "source", "entered_by")},
        )
        own = {"tenant_id": uow.tenant_id, "entered_by": uow.ctx.principal.user_id}
        await uow.session.execute(stmt, [own | dict(row) for row in rows])
