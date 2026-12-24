"""SQL فهرست‌ها، پارامترهای OpenAPI و cursor بی پایگاه داده (INV-API-07، INV-API-08)."""

from __future__ import annotations

import base64
import inspect
import json
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

import pytest
from pydantic import TypeAdapter
from sqlalchemy import Column, Date, Integer, MetaData, Numeric, Table, Text, Uuid, select
from sqlalchemy.dialects import postgresql
from tests.support.problems import raises_problem

from hesabketab.kernel.http.cursor import MAX_CURSOR, _mac, decode_cursor, encode_cursor, fingerprint
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.http.listing import (
    Filter,
    FilterSpec,
    KeysetQuery,
    ListRequest,
    Op,
    SortSpec,
    choice,
    ranged,
    searchable,
)

T = Table(
    "t",
    MetaData(),
    Column("id", Uuid),
    Column("day", Date),
    Column("amount", Numeric(19, 4)),
    Column("rank", Integer),
    Column("status", Text),
    Column("name_search", Text),
)


class Status(StrEnum):
    A = "a"
    B = "b"


SORT = SortSpec({"day": T.c.day, "amount": T.c.amount, "rank": T.c.rank}, id=T.c.id, default="-day")
FILTERS = FilterSpec(
    {
        "status": choice(T.c.status, Status, nullable=True),
        "day": ranged(T.c.day, date),
        "name": searchable(T.c.name_search),
    },
    search=(T.c.name_search, T.c.status),
)
LIST = KeysetQuery(SORT, FILTERS)


def where(stmt: Any) -> str:
    compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})  # type: ignore[no-untyped-call]
    return " ".join(str(compiled).split("WHERE", 1)[1].split())


def page(sort: str, after: tuple[Any, ...] | None = None) -> str:
    return where(
        LIST.apply(select(T.c.id), ListRequest(limit=10, sort=SORT.parse(sort), after=after)).where(T.c.rank == 1)
    )


ID = UUID(int=9)
DAY = date(2027, 3, 21)


@pytest.mark.inv("INV-API-07")
def test_one_direction_uses_the_row_comparison() -> None:
    """شکل ردیفی شرط، همان چیزی است که ایندکس ترکیبی را کامل به کار می‌گیرد."""
    sql = page("-day", (DAY, ID))
    assert "(t.day, t.id) < ('2027-03-21'," in sql
    assert sql.endswith("ORDER BY t.day DESC, t.id DESC LIMIT 11")
    assert "(t.day, t.amount, t.id) > (" in page("day,amount", (DAY, Decimal(5), ID))


@pytest.mark.inv("INV-API-07")
def test_mixed_directions_use_the_lexicographic_chain() -> None:
    sql = page("-day,rank", (DAY, 3, ID))
    bound = "'2027-03-21'"
    assert sql.startswith(f"t.day <= {bound} AND (t.day < {bound} OR t.day = {bound} AND (t.rank > 3 OR t.rank = 3")
    assert sql.endswith("ORDER BY t.day DESC, t.rank ASC, t.id DESC LIMIT 11")


def test_filters_become_conditions() -> None:
    def condition(name: str, op: Op, value: Any = True) -> str:
        return where(FILTERS.apply(select(T.c.id), ListRequest(filters=(Filter(name, op, value),))))

    assert condition("status", Op.EQ, Status.A) == "t.status = 'a'"
    assert condition("status", Op.NE, Status.A) == "t.status IS DISTINCT FROM 'a'"
    assert condition("status", Op.NIN, (Status.A,)) == "(t.status NOT IN ('a')) OR t.status IS NULL"
    assert condition("status", Op.ISNULL) == "t.status IS NULL"
    assert condition("status", Op.ISNULL, value=False) == "t.status IS NOT NULL"
    assert condition("day", Op.BETWEEN, (DAY, DAY)) == "t.day BETWEEN '2027-03-21' AND '2027-03-21'"
    # نویسه‌های LIKE خنثی می‌شوند و رقم فارسی همان رقم است
    assert "LIKE '10/%%'" in condition("name", Op.STARTSWITH, "۱۰%")
    every_word = where(FILTERS.apply(select(T.c.id), ListRequest(q="علي ۱۲")))
    assert every_word.count("t.name_search") == every_word.count("t.status") == 2
    assert "علی" in every_word
    assert "12" in every_word


@pytest.mark.inv("INV-API-08")
@pytest.mark.parametrize("sort", ["", "colour", "day,day", "-day,day", "day,,rank", " day", "day,amount,rank,day,rank"])
def test_unknown_sort_keys(sort: str) -> None:
    with raises_problem(ErrorCode.FILTER_UNSUPPORTED):
        SORT.parse(sort)


def test_specs_are_checked_when_they_are_written() -> None:
    with raises_problem(ErrorCode.FILTER_UNSUPPORTED):
        SortSpec({"day": T.c.day}, id=T.c.id, default="-created_at")
    for name in ("limit", "cursor", "sort", "q", "include_total", "a__b"):
        with pytest.raises(ValueError, match="filter names"):
            FilterSpec({name: choice(T.c.status, str)})


def test_every_filter_is_a_typed_parameter() -> None:
    parameters = inspect.signature(LIST.request).parameters
    assert list(parameters) == [
        "http", "limit", "cursor", "sort", "include_total", "q",
        "status", "status__ne", "status__in", "status__nin", "status__isnull",
        "day", "day__gt", "day__gte", "day__lt", "day__lte", "day__between",
        "name__contains", "name__startswith",
    ]  # fmt: skip
    assert parameters["status"].annotation == Status | None
    assert parameters["day__gte"].annotation == date | None
    assert "q" not in inspect.signature(KeysetQuery(SORT).request).parameters


# ---------------------------------------------------------------- cursor

KEY = b"k" * 32
TYPES: list[TypeAdapter[Any]] = [TypeAdapter(datetime), TypeAdapter(Decimal), TypeAdapter(UUID)]
VALUES = (datetime(2027, 3, 20, 20, 30, 0, 123456, tzinfo=UTC), Decimal("0.1000"), ID)


def test_a_cursor_keeps_exact_values() -> None:
    cursor = encode_cursor(KEY, "s", VALUES)
    assert decode_cursor(KEY, "s", cursor, TYPES) == VALUES
    assert not set(cursor) - set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_.")


@pytest.mark.inv("INV-API-07")
def test_a_cursor_we_make_is_a_cursor_we_take() -> None:
    """نام فارسی بلند در چند کلید مرتب‌سازی: صفحهٔ دوم نباید cursor خود ما را «بدشکل» بخواند."""
    text = TypeAdapter(str)
    for char in ("م", "\u200c", "😀", "\\", '"'):
        keys = [char * 300] * 4
        cursor = encode_cursor(KEY, fingerprint("s"), [*keys, UUID(int=7)])
        assert len(cursor) <= MAX_CURSOR
        assert decode_cursor(KEY, fingerprint("s"), cursor, [*[text] * 4, TypeAdapter(UUID)]) == (*keys, UUID(int=7))
    with pytest.raises(RuntimeError, match="too long for a cursor"):
        encode_cursor(KEY, "s", ["م" * 5000, UUID(int=7)])


def test_a_cursor_of_another_list() -> None:
    cursor = encode_cursor(KEY, "s", VALUES)
    with raises_problem(ErrorCode.PAGINATION_CURSOR_MISMATCH):
        decode_cursor(KEY, "other", cursor, TYPES)
    with raises_problem(ErrorCode.PAGINATION_CURSOR_MISMATCH):
        decode_cursor(KEY, "s", cursor, TYPES[:2])
    with raises_problem(ErrorCode.PAGINATION_CURSOR_INVALID):  # نوع ستون عوض شده است
        decode_cursor(KEY, "s", cursor, [TypeAdapter(int), *TYPES[1:]])
    with raises_problem(ErrorCode.PAGINATION_CURSOR_INVALID):  # کلید امضا عوض شده است
        decode_cursor(b"x" * 32, "s", cursor, TYPES)


def test_a_cursor_of_another_version() -> None:
    payload = base64.urlsafe_b64encode(json.dumps({"v": 2, "s": "s", "k": [], "id": "x"}).encode()).decode().rstrip("=")
    signed = f"{payload}.{base64.urlsafe_b64encode(_mac(KEY, payload)).decode().rstrip('=')}"
    with raises_problem(ErrorCode.PAGINATION_CURSOR_INVALID):
        decode_cursor(KEY, "s", signed, TYPES)


def test_the_fingerprint_separates_its_parts() -> None:
    assert fingerprint("a", "bc") != fingerprint("ab", "c")
    assert fingerprint(None, "a") != fingerprint("a", None)
