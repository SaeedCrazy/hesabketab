"""نام‌ها و برچسب‌ها همیشه با یک شکل فارسی ذخیره می‌شوند (INV-TXT-03): ی و ک عربی، فاصلهٔ اضافه و نویسهٔ پنهان نه."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

import psycopg
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from tests.support.custom_fields import add_field, field_def, scoped
from tests.support.database import Database
from tests.support.numbering import add_device
from tests.support.runtime import rows
from tests.support.tenants import SeedTenant

from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.text.normalize import fa_normalize_text

pytestmark = pytest.mark.db
SHARED = settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])


def _role(db: Database, tenant: SeedTenant) -> UUID:
    identifier = uuid7()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.role (tenant_id, id, code, name) VALUES (%s, %s, %s, 'نقش')",
            (tenant.id, identifier, f"r{identifier.hex[-12:]}"),
        )
    return identifier


def _attachment(db: Database, tenant: SeedTenant) -> UUID:
    identifier = uuid7()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.attachment (tenant_id, id, storage_backend, bucket, object_key, file_name,"
            " encryption_key_ref) VALUES (%s, %s, 's3', 'hk', %s, 'فاکتور.pdf', 'dek/1')",
            (tenant.id, identifier, f"t/{tenant.id}/2026/11/{identifier}"),
        )
    return identifier


def _field(db: Database, tenant: SeedTenant) -> UUID:
    field = field_def(f"f{uuid7().hex[-12:]}", "text")
    with scoped(db, tenant.id) as conn:
        add_field(conn, tenant.id, field)
    return field.id


# ستون ← (بلندترین متن، سازندهٔ ردیف)
COLUMNS: dict[tuple[str, str], tuple[int, Callable[[Database, SeedTenant], UUID]]] = {
    ("core.app_user", "display_name"): (200, lambda _, tenant: tenant.owner.user_id),
    ("core.role", "name"): (100, _role),
    ("core.device", "name"): (100, add_device),
    ("core.custom_field_def", "label_fa"): (100, _field),
    ("core.attachment", "file_name"): (255, _attachment),
}
TEXT = st.text(
    st.one_of(st.sampled_from("يكىةئۀ٠١٥۱۵ \u200c\u200f\u0640\u064b\u00a0آأإپگ1a-_"), st.characters(codec="utf-8")),
    max_size=14,
)


@pytest.mark.inv("INV-TXT-03")
@pytest.mark.parametrize("where", COLUMNS, ids=".".join)
@given(texts=st.lists(TEXT, min_size=1, max_size=8))
@example(texts=["علي", "كتاب", "دو  فاصله", " لبه ", "عـــلی", "می\u200cشود", "۱۲۳", "123"])
@example(texts=["\U0001ccd6\U0001ccf9"])  # حرفی که یونیکد پایتون ۳٫۱۳ ندارد و یونیکد PostgreSQL 18 دارد
@SHARED
def test_a_declared_column_keeps_only_normalized_text(
    db: Database, tenant_a: SeedTenant, where: tuple[str, str], texts: list[str]
) -> None:
    """ستون دقیقاً همان متنی را می‌پذیرد که نرمال‌ساز پایتون آن را عوض نمی‌کند، پس خروجی سرویس هیچ‌وقت رد نمی‌شود."""
    (table, column), (longest, make) = where, COLUMNS[where]
    identifier = make(db, tenant_a)
    update = f"UPDATE {table} SET {column} = %s WHERE id = %s"
    with scoped(db, tenant_a.id) as conn:
        for text in texts:
            clean = fa_normalize_text(text.replace("\x00", ""))
            for value in {text.replace("\x00", ""), clean}:
                fits = value == clean and 1 <= len(value) <= longest
                fits = fits and not (table == "core.attachment" and set(value) & set("/\\"))
                assert _accepted(conn, update, value, identifier) == fits, (table, value)
        conn.rollback()


def _accepted(conn: psycopg.Connection[Any], update: str, value: str, identifier: UUID) -> bool:
    try:
        with conn.transaction():
            assert conn.execute(update, (value, identifier)).rowcount == 1
    except psycopg.errors.CheckViolation:
        return False
    return True


@pytest.mark.inv("INV-TXT-03")
def test_the_database_has_no_other_normalized_column_without_a_test(db: Database) -> None:
    """ستون تازه‌ای که CHECK نرمال دارد باید این‌جا یا در آزمون برش خودش بیاید."""
    found = rows(
        db,
        "SELECT conrelid::regclass::text AS of_table, a.attname::text AS of_column FROM pg_constraint c"
        " JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = ANY (c.conkey)"
        " WHERE contype = 'c' AND connamespace = 'core'::regnamespace"
        " AND pg_get_constraintdef(c.oid) LIKE '%%fa_normalize_text%%'",
    )
    others = {("core.print_template", "name"), ("core.letterhead", "address")}  # برش الگوی چاپ
    assert {(row["of_table"], row["of_column"]) for row in found} == set(COLUMNS) | others
