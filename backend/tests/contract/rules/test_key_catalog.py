"""فهرست کلیدهای قواعد: هر تعریفی که پایگاه داده دارد برای پایتون خواندنی و با قرارداد §۵-۱ سازگار است (INV-RUL-01)."""

from __future__ import annotations

import re
from typing import get_args

import psycopg
import pytest
from psycopg.rows import dict_row
from tests.support.database import Database
from tests.support.runtime import rows
from tests.support.source import sources

from hesabketab import registry
from hesabketab.rules.api.base import ValueType
from hesabketab.rules.domain.evaluation import ParamDef
from hesabketab.rules.domain.values import REDENOMINATION_KEY
from hesabketab.rules.infra.base import definition_of

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-RUL-01")]
KEY = re.compile(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+){1,6}")
NUMBERS = {"money", "decimal", "percent", "ratio", "integer"}


@pytest.fixture
def catalog(db: Database) -> dict[str, ParamDef]:
    with db.admin() as conn, conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT * FROM rules.param_def")
        return {row["key"]: definition_of(row) for row in cur.fetchall()}


def test_every_definition_is_consistent(db: Database, catalog: dict[str, ParamDef]) -> None:
    domains = {r["key"]: r["domain"] for r in rows(db, "SELECT key, domain FROM rules.param_def")}
    types = set(get_args(ValueType.__value__))
    assert len(catalog) > 90
    for key, found in catalog.items():
        assert KEY.fullmatch(key), key
        assert key.startswith(f"{domains[key]}."), key
        assert found.value_type in types, key
        assert re.fullmatch(r"ir\.[a-z][a-z0-9_.]*", found.package_code), key
        assert (found.unit == "IRR") if found.value_type == "money" else found.unit != "IRR", key
        assert (found.enum_values is not None) == (found.value_type == "enum"), key
        assert bool(found.override_levels) == (found.override_policy != "none"), key
        assert found.value_fields is None or found.value_type == "json", key
        if found.bounded:  # کف و سقف فقط برای چیزی که اندازه دارد
            assert found.value_type in NUMBERS, key


def test_legal_floors_and_ceilings_are_marked(catalog: dict[str, ParamDef]) -> None:
    """کلیدهایی که قانون بسته: مزد کف دارد و مقسوم‌علیه ساعتی سقف؛ نرخ مالیات و بیمه اصلاً جایگزین نمی‌پذیرد."""
    assert catalog["payroll.wage.min_daily"].override_policy == "floor"
    assert catalog["payroll.time.hourly_divisor"].override_policy == "ceiling"
    assert catalog["tax.vat.general_rate"].override_policy == "none"
    assert catalog[REDENOMINATION_KEY].package_code == "ir.general"


def test_the_list_of_keys_only_grows(db: Database, catalog: dict[str, ParamDef]) -> None:
    key = "payroll.wage.min_daily"
    for change in (
        f"UPDATE rules.param_def SET value_type = 'decimal', unit = NULL WHERE key = '{key}'",
        f"UPDATE rules.param_def SET package_code = 'ir.general' WHERE key = '{key}'",
        f"UPDATE rules.param_def SET qualifier_kind = 'code' WHERE key = '{key}'",
        "UPDATE rules.param_def SET enum_values = '{principal}' WHERE key = 'tax.consignment.default_model'",
        f"DELETE FROM rules.param_def WHERE key = '{key}'",
    ):
        with db.admin() as conn, pytest.raises(psycopg.Error, match="HK_RULES_DEF_IMMUTABLE"):
            conn.execute(change)


def test_keys_named_in_code_exist(catalog: dict[str, ParamDef]) -> None:
    """رشته‌ای که به شکل کلید قواعد است ولی در فهرست نیست، نخستین بار هنگام محاسبهٔ مشتری خطا می‌داد."""
    known = {"tax", "payroll", "assets", "currency", "retention"}
    declared: set[str] = set()
    for spec in registry.load_specs():
        declared |= {p.code for p in spec.permissions} | {s.key for s in spec.settings} | set(spec.publishes)
    named = {
        text
        for source in sources()
        if "/_spec/" not in source.name
        for _, text in source.strings
        if KEY.fullmatch(text) and text.split(".", 1)[0] in known
    }
    assert REDENOMINATION_KEY in named
    assert named - declared - set(catalog) == set()
