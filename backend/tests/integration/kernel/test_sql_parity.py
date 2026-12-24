"""متن فارسی و گرد کردن پول در SQL و Python یک نتیجه دارند (INV-TXT-01؛ `ledger.round_amount`، ۰۳ §۵-۹).

بردارهای مشترک `testdata/` را هر سه پیاده‌سازی می‌خوانند؛ این‌جا ورودی تصادفی هم با خود PostgreSQL سنجیده می‌شود.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator
from decimal import Decimal
from typing import Any, get_args

import psycopg
import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from tests.support.database import Database
from tests.support.vectors import vectors

from hesabketab.kernel.money.amount import RoundingMode, round_amount
from hesabketab.kernel.text.normalize import fa_normalize_ident, fa_normalize_text, fa_search_key

pytestmark = pytest.mark.db

NORMALIZE = "SELECT core.fa_normalize_text(%(v)s), core.fa_normalize_ident(%(v)s), core.fa_search_key(%(v)s)"
ROUND = "SELECT ledger.round_amount(%s::numeric, %s::smallint, %s)"
# ی و ک عربی، همزه، تنوین و کشیده، نیم‌فاصله و کنترل‌های جهت، رقم سه خط، فاصله‌های ناهمسان و شکل‌های نمایشی عربی
CODE_POINTS = (
    *(0x064A, 0x0649, 0x0626, 0x0643, 0x06A9, 0x06CC, 0x0623, 0x0625, 0x0622, 0x0627, 0x0629, 0x06C0, 0x0647, 0x0624),
    *(0x0648, 0x0640, 0x200B, 0x200C, 0x200D, 0x200E, 0x200F, 0x202A, 0x2069, 0xFEFF, 0x00A0, 0x2009, 0x3000, 0xFDFC),
    *(*range(0x064B, 0x0656), *range(0x0660, 0x066D), *range(0x06F0, 0x06FA), 0xFEFB, 0xFE8D, 0xFF11),
)
ALPHABET = st.one_of(
    st.sampled_from([chr(c) for c in CODE_POINTS] + list(" \t\n\r09azAZ-_/.")),
    st.characters(exclude_categories=["Cs", "Cn"], exclude_characters="\x00"),
)


@pytest.fixture(scope="module")
def sql(data_plane_db: tuple[str, str]) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    with Database(data_plane_db[0]).connect("hk_app") as connection:
        connection.autocommit = True
        yield connection


def normalized(value: str) -> tuple[str, str, str]:
    return fa_normalize_text(value), fa_normalize_ident(value), fa_search_key(value)


@pytest.mark.inv("INV-TXT-01")
def test_text_vectors_match_sql(sql: psycopg.Connection[tuple[object, ...]]) -> None:
    for vector in vectors("text/fa_norm_v1.json")["vectors"]:
        expected = (vector["text"], vector["ident"], vector["search"])
        assert sql.execute(NORMALIZE, {"v": vector["input"]}).fetchone() == expected, vector["id"]


@pytest.mark.inv("INV-TXT-01")
@given(value=st.text(ALPHABET, max_size=40))
def test_property_text_matches_sql(sql: psycopg.Connection[tuple[object, ...]], value: str) -> None:
    assert sql.execute(NORMALIZE, {"v": value}).fetchone() == normalized(value)


@pytest.mark.inv("INV-TXT-02")
@example("محم\u0651\u0640\u064eد")
@example("J\u030c")
@given(value=st.text(ALPHABET, max_size=40))
def test_property_sql_accepts_what_it_normalized(sql: psycopg.Connection[tuple[object, ...]], value: str) -> None:
    """قید `CHECK (x = core.fa_normalize_text(x))` خروجی نرمال‌ساز برنامه را می‌پذیرد."""
    stored = dict(zip(("t", "i", "k"), normalized(value), strict=True))
    again = "SELECT core.fa_normalize_text(%(t)s), core.fa_normalize_ident(%(i)s), core.fa_search_key(%(k)s)"
    assert sql.execute(again, stored).fetchone() == tuple(stored.values())


@pytest.mark.inv("INV-TXT-01")
def test_every_character_matches_sql(sql: psycopg.Connection[tuple[object, ...]]) -> None:
    """تک‌تک نویسه‌ها میان دو حرف: تفاوت جدول یونیکد PostgreSQL و Python همین‌جا دیده می‌شود. کدی که برای Python هنوز
    نویسه نیست هم می‌آید، چون شاید برای PostgreSQL باشد. صفحه‌های ۴ تا ۱۳ یونیکد هیچ نویسه‌ای ندارند."""
    planes = (*range(1, 0x40000), *range(0xE0000, 0xF0000))
    characters = [chr(c) for c in planes if unicodedata.category(chr(c)) not in {"Cs", "Co"}]
    rows = sql.execute(
        "SELECT v, core.fa_normalize_text(v), core.fa_normalize_ident(v), core.fa_search_key(v)"
        "  FROM unnest(%s::text[]) AS v",
        [[f"ب{c}ا" for c in characters]],
    ).fetchall()
    assert len(rows) == len(characters) > 300_000
    assert [hex(ord(str(row[0])[1])) for row in rows if row[1:] != normalized(str(row[0]))] == []


def test_rounding_vectors_match_sql(sql: psycopg.Connection[tuple[object, ...]]) -> None:
    for row in vectors("money/rounding.json")["rounding"]:
        got = sql.execute(ROUND, (row["value"], row["minor_unit"], row["mode"])).fetchone()
        assert got == (Decimal(row["expected"]),), row


@given(
    value=st.decimals(-(10**24), 10**24, places=16, allow_nan=False),
    minor=st.integers(0, 4),
    mode=st.sampled_from(get_args(RoundingMode)),
)
def test_property_rounding_matches_sql(
    sql: psycopg.Connection[tuple[object, ...]], value: Decimal, minor: int, mode: Any
) -> None:
    assert sql.execute(ROUND, (value, minor, mode)).fetchone() == (round_amount(value, minor, mode),)
