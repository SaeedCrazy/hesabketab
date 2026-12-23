"""هر `DbFn` کد با `pg_proc` یکی است: نام و نوع پارامتر، ستون‌های نتیجه، حق اجرا (برنامهٔ فاز ۱ §۱.۴)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from types import NoneType
from typing import Any
from uuid import UUID

import psycopg
import pytest
from sqlalchemy import ARRAY, Date, Integer, Numeric, SmallInteger, String, Text, Uuid
from tests.support.database import Database
from tests.support.declared import declared, fn_problems

from hesabketab.kernel.db.fn import DbFn

pytestmark = pytest.mark.db


@pytest.fixture
def conn(db: Database) -> Iterator[psycopg.Connection[Any]]:
    with db.admin() as connection:
        yield connection


def test_every_declared_function_matches_the_catalog(conn: psycopg.Connection[Any]) -> None:
    assert [p for path, fn in declared(DbFn) for p in fn_problems(conn, path, fn)] == []


@dataclass(frozen=True, slots=True)
class NumberRow:
    number_id: UUID
    value: int
    formatted: str


@dataclass(frozen=True, slots=True)
class WrongNumberRow:
    number_id: UUID
    value: str
    formatted: str


@dataclass(frozen=True, slots=True)
class MissingColumn:
    number_id: UUID


@dataclass(frozen=True, slots=True)
class Gap:
    posting_key: str
    owner_module: str
    problem: str
    detail: str | None


NUMBER: dict[str, Any] = {
    "p_series_id": Uuid(),
    "p_period_key": Text(),
    "p_template": Text(),
    "p_doc_type": Text(),
    "p_doc_id": Uuid(),
}
ROUND: dict[str, Any] = {"p_value": Numeric(), "p_minor": SmallInteger()}
GAPS: dict[str, Any] = {"p_company_id": Uuid(), "p_on": Date(), "p_keys": ARRAY(Text)}
CORE, LEDGER = "hesabketab.core.infra.numbering.X", "hesabketab.ledger.infra.posting.X"


@pytest.mark.parametrize(
    ("path", "fn", "problems"),
    [
        (CORE, DbFn("core.number_next", NUMBER, NumberRow), []),
        (LEDGER, DbFn("ledger.round_amount", ROUND, Decimal), []),
        (LEDGER, DbFn("ledger.round_amount", ROUND | {"p_mode": String()}, Decimal), []),
        (LEDGER, DbFn("ledger.mapping_gaps", GAPS, Gap, many=True), []),
        (LEDGER, DbFn("core.fa_normalize_text", {"p": Text()}, str), []),
        (LEDGER, DbFn("ledger.no_such", {}, int), ["matches 0 functions; catalog has no such function"]),
        (CORE, DbFn("core.number_next", {"p_series": Uuid()}, NumberRow), ["matches 0 functions"]),
        (LEDGER, DbFn("ledger.round_amount", {"p_value": Numeric()}, Decimal), ["matches 0 functions"]),
        (LEDGER, DbFn("ledger.round_amount", ROUND | {"p_minor": Text()}, Decimal), ["p_minor is int2, not TEXT"]),
        (LEDGER, DbFn("ledger.round_amount", ROUND, int), ["returns numeric, not int"]),
        (LEDGER, DbFn("ledger.round_amount", ROUND, Decimal, many=True), ["many=True"]),
        (CORE, DbFn("core.number_next", NUMBER, WrongNumberRow), ["result column value is int8"]),
        (CORE, DbFn("core.number_next", NUMBER, MissingColumn), ["result columns are"]),
        (LEDGER, DbFn("core.number_next", NUMBER, NumberRow), ["changes data of core from another module"]),
        (
            LEDGER,
            DbFn("ledger.mapping_gaps", {"p_company_id": Uuid()}, Gap, many=True),
            ["relies on DEFAULT CURRENT_DATE of p_on"],
        ),
        (CORE, DbFn("core.sync_system_roles", {"p_tenant": Uuid()}, int), ["neither hk_app nor hk_dispatcher"]),
    ],
    ids=lambda v: None if isinstance(v, str) else getattr(v, "name", "ok" if v == [] else "caught"),
)
def test_the_registry_check_itself(
    conn: psycopg.Connection[Any], path: str, fn: DbFn[Any], problems: list[str]
) -> None:
    found = fn_problems(conn, path, fn)
    assert len(found) == len(problems), found
    for expected, actual in zip(problems, found, strict=True):
        assert expected in actual


def test_types_that_do_not_match_are_named(conn: psycopg.Connection[Any]) -> None:
    void: DbFn[None] = DbFn("ledger.round_amount", ROUND | {"p_mode": Integer()}, NoneType)
    assert len(fn_problems(conn, LEDGER, void)) == 2
    when: DbFn[datetime] = DbFn("ledger.round_amount", ROUND, datetime)
    assert "not datetime" in fn_problems(conn, LEDGER, when)[0]
