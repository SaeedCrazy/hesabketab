"""هر جدول اعلام‌شده در `infra/tables_<area>.py` با کاتالوگ یکی است (برنامهٔ فاز ۱ §۱.۴)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from sqlalchemy import (
    ARRAY,
    Boolean,
    Date,
    DateTime,
    Integer,
    Numeric,
    TableClause,
    Text,
    Uuid,
    column,
    table,
)
from sqlalchemy.dialects.postgresql import ENUM, INET, JSONB
from tests.support.database import Database
from tests.support.declared import declared, table_problems

pytestmark = pytest.mark.db
CORE = "hesabketab.core.infra.tables_x.T"


@pytest.fixture
def conn(db: Database) -> Iterator[psycopg.Connection[Any]]:
    with db.admin() as connection:
        yield connection


def test_every_declared_table_matches_the_catalog(conn: psycopg.Connection[Any]) -> None:
    assert [p for path, t in declared(TableClause) for p in table_problems(conn, path, t)] == []


def core_table(name: str, *columns: Any) -> TableClause:
    return table(name, *columns, schema="core")


@pytest.mark.parametrize(
    ("path", "declaration", "problems"),
    [
        (
            CORE,
            core_table(
                "audit_log",
                column("id", Uuid),
                column("occurred_at", DateTime(timezone=True)),
                column("ip", INET),
                column("details", Text),
                column("action", Text),
            ),
            [],
        ),
        (CORE, core_table("permission", column("scope_dimensions", ARRAY(Text)), column("risk", Text)), []),
        (CORE, core_table("company", column("row_version", Integer), column("is_active", Boolean)), []),
        (CORE, core_table("outbox_event", column("payload", JSONB), column("seq", Integer)), []),
        (
            "hesabketab.ledger.infra.tables_x.T",
            table(
                "journal",
                column("journal_date", Date),
                column("total_debit_base", Numeric),
                column("input_amount_unit", ENUM(name="amount_unit", schema="core", create_type=False)),
                schema="ledger",
            ),
            [],
        ),
        (
            "hesabketab.ledger.infra.tables_x.T",
            table("journal", column("input_amount_unit", Text), schema="ledger"),
            ["column input_amount_unit is enum, not Text()"],
        ),
        (CORE, core_table("no_such", column("id", Uuid)), ["core.no_such does not exist"]),
        (CORE, core_table("company", column("title", Text)), ["column title does not exist"]),
        (CORE, core_table("company", column("row_version", Text)), ["column row_version is int4, not Text()"]),
        (CORE, core_table("company", column("created_at", DateTime)), ["column created_at is timestamptz"]),
        (CORE, core_table("company", column("name")), ["column name is text, not NullType()"]),
        (
            "hesabketab.ledger.infra.tables_x.T",
            core_table("company", column("id", Uuid)),
            ["schema core does not belong to this module"],
        ),
    ],
    ids=lambda v: v.name if isinstance(v, TableClause) else None if isinstance(v, str) else "ok" if v == [] else "bad",
)
def test_the_drift_check_itself(
    conn: psycopg.Connection[Any], path: str, declaration: TableClause, problems: list[str]
) -> None:
    found = table_problems(conn, path, declaration)
    assert len(found) == len(problems), found
    for expected, actual in zip(problems, found, strict=True):
        assert expected in actual
