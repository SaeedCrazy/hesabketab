"""INV-API-07: پیمایش cursor با هر ترکیب جهت و با درج هم‌زمان، نه تکرار دارد و نه جاافتادگی (PostgreSQL واقعی)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from pydantic import TypeAdapter
from sqlalchemy import Column, Date, DateTime, MetaData, Numeric, Table, Text, Uuid, insert, select
from sqlalchemy.ext.asyncio import AsyncEngine
from tests.support.database import Database

from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.http.cursor import decode_cursor, encode_cursor
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.http.listing import KeysetQuery, ListRequest, SortSpec
from hesabketab.kernel.settings import Settings

ROW = Table(
    "hk_test_row",
    MetaData(),
    Column("id", Uuid, primary_key=True),
    Column("at", DateTime(timezone=True), nullable=False),
    Column("day", Date, nullable=False),
    Column("amount", Numeric(19, 4), nullable=False),
    Column("name", Text, nullable=False),
)
KEY = b"k" * 32
QUERY = KeysetQuery(SortSpec({c: ROW.c[c] for c in ("at", "day", "amount", "name")}, id=ROW.c.id, default="-at"))

_START = datetime(2027, 3, 20, 20, 30, tzinfo=UTC)  # نیمه‌شب تهران، آغاز سال ۱۴۰۶
rows = st.builds(
    lambda at, day, amount, name: {
        "id": uuid4(),
        "at": _START + timedelta(microseconds=at),
        "day": date(2028, 2, 28) + timedelta(days=day),
        "amount": Decimal(amount) / 4,
        "name": name,
    },
    st.integers(0, 2),
    st.integers(0, 2),
    st.integers(-2, 2),
    st.sampled_from(["", "الف", "ی", "a", "B", "۱"]),
)
terms = st.lists(st.sampled_from(["at", "day", "amount", "name"]), min_size=1, max_size=4, unique=True)


@pytest.fixture
def engine(db: Database, app_settings: Settings) -> Iterator[tuple[asyncio.Runner, AsyncEngine]]:
    with db.admin() as conn:
        conn.execute(
            "CREATE TABLE public.hk_test_row (id uuid PRIMARY KEY, at timestamptz NOT NULL, day date NOT NULL,"
            " amount numeric(19,4) NOT NULL, name text NOT NULL)"
        )
        conn.execute("GRANT SELECT, INSERT, TRUNCATE ON public.hk_test_row TO hk_app")
        conn.execute("GRANT USAGE ON SCHEMA public TO hk_app")
    with asyncio.Runner() as runner:
        router = DbRouter(app_settings)
        try:
            yield runner, router.primary
        finally:
            runner.run(router.dispose())


async def _insert(engine: AsyncEngine, new: list[dict[str, Any]]) -> None:
    if new:
        async with engine.begin() as conn:
            await conn.execute(insert(ROW), new)


async def _walk(engine: AsyncEngine, req: ListRequest, arrivals: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """همان کاری که `KeysetQuery.page` می‌کند، با تراکنش جدا برای هر صفحه و درج میان صفحه‌ها."""
    seen: list[dict[str, Any]] = []
    waiting = iter(arrivals)
    types = QUERY.sort.types(req.sort)
    while True:
        async with engine.begin() as conn:
            page = [dict(r) for r in (await conn.execute(QUERY.apply(select(ROW), req))).mappings()]
        more, page = len(page) > req.limit, page[: req.limit]
        seen += page
        if not more:
            return seen
        last = [page[-1][f"hk_key_{i}"] for i in range(len(types))]
        cursor = encode_cursor(KEY, "scope", last)  # رفت و برگشت واقعی از متن cursor
        req = replace(req, after=decode_cursor(KEY, "scope", cursor, types))
        await _insert(engine, next(waiting, []))


@pytest.mark.db
@pytest.mark.fresh_db
@pytest.mark.inv("INV-API-07")
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
@given(
    initial=st.lists(rows, max_size=14),
    arrivals=st.lists(st.lists(rows, max_size=3), max_size=8),
    names=terms,
    flips=st.lists(st.booleans(), min_size=4, max_size=4),
    limit=st.integers(1, 5),
)
def test_a_walk_neither_repeats_nor_skips(
    engine: tuple[asyncio.Runner, AsyncEngine],
    initial: list[dict[str, Any]],
    arrivals: list[list[dict[str, Any]]],
    names: list[str],
    flips: list[bool],
    limit: int,
) -> None:
    runner, database = engine

    async def scenario() -> list[dict[str, Any]]:
        async with database.begin() as conn:
            await conn.exec_driver_sql("TRUNCATE public.hk_test_row")
        await _insert(database, initial)
        text = ",".join(("-" if flip else "") + name for name, flip in zip(names, flips, strict=False))
        return await _walk(database, ListRequest(limit=limit, sort=QUERY.sort.parse(text)), arrivals)

    seen = [row["id"] for row in runner.run(scenario())]
    assert len(seen) == len(set(seen))
    assert {row["id"] for row in initial} <= set(seen)


@given(position=st.integers(0, 400), bit=st.integers(0, 6))
@example(position=0, bit=0)
@example(position=-1, bit=0)  # بیت‌های بی‌کار آخرین نویسهٔ base64
@example(position=-1, bit=1)
def test_any_changed_character_is_refused(position: int, bit: int) -> None:
    cursor = encode_cursor(KEY, "scope", [_START, UUID(int=7)])
    types: list[TypeAdapter[Any]] = [TypeAdapter(datetime), TypeAdapter(UUID)]
    assert decode_cursor(KEY, "scope", cursor, types) == (_START, UUID(int=7))
    position %= len(cursor)
    forged = cursor[:position] + chr(ord(cursor[position]) ^ (1 << bit)) + cursor[position + 1 :]
    with pytest.raises(ProblemError) as caught:
        decode_cursor(KEY, "scope", forged, types)
    assert caught.value.code is ErrorCode.PAGINATION_CURSOR_INVALID
