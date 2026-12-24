"""کاتالوگ تنظیمات (INV-SET-04): هیچ پارامتر قانونی در تنظیمات نیست، و کد و پایگاه داده یک فهرست دارند."""

from __future__ import annotations

import importlib
import pkgutil
import re
from typing import Any

import pytest
from tests.support.database import Database
from tests.support.runtime import rows

import hesabketab
from hesabketab.core.api.settings import SettingKey
from hesabketab.core.domain.settings import SCHEMA_KEYWORDS, Level, SettingDefinition, value_problems
from hesabketab.kernel.modules import SettingSpec
from hesabketab.registry import specs_by_name

pytestmark = pytest.mark.db

# نرخ، سقف، معافیت و مدت قانونی فقط در موتور قواعد است، تاریخ‌دار و با مرجع (D-13)
LEGAL_WORDS = frozenset(
    {
        "accounting_records", "allowance", "bracket", "brackets", "bonus", "ceiling", "duty", "duties", "eidi",
        "exemption", "exempt", "insurance", "legal", "levy", "minimum_wage", "overtime", "penalty", "rate", "rates",
        "salary", "seniority", "severance", "stamp", "statutory", "surcharge", "vat", "wage", "withholding",
    }
)  # fmt: skip
# کلیدهای هسته که برش دیگری اعلام می‌کند (هویت، پیوست، اعلان)
OTHER_AREAS = re.compile(r"core\.(security|attachment|notification)\.")


def definitions(db: Database) -> dict[str, SettingDefinition]:
    found = {}
    for row in rows(db, "SELECT * FROM core.setting_def WHERE module <> 'test' ORDER BY key"):
        row.pop("introduced_in")
        found[row["key"]] = SettingDefinition(
            **{k: v for k, v in row.items() if k not in {"deprecated_at", "enum_values", "allowed_levels"}},
            enum_values=tuple(row["enum_values"]) if row["enum_values"] is not None else None,
            allowed_levels=frozenset(map(Level, row["allowed_levels"])),
            is_deprecated=row["deprecated_at"] is not None,
        )
    return found


def declared() -> dict[str, SettingSpec]:
    return {s.key: s for spec in specs_by_name().values() for s in spec.settings}


@pytest.mark.inv("INV-SET-04")
def test_no_legal_parameters_in_settings(db: Database) -> None:
    keys = set(definitions(db))
    assert len(keys) > 40
    words = {key: set(re.split(r"[._]", key)) | set(key.split(".")) for key in keys}
    assert {key for key, found in words.items() if found & LEGAL_WORDS} == set()
    legal = {row["key"] for row in rows(db, "SELECT key FROM rules.param_def")}
    assert legal
    assert keys & legal == set()


@pytest.mark.inv("INV-SET-04")
@pytest.mark.parametrize(
    "key", ["tax.vat.rate", "payroll.minimum_wage", "sales.stamp_duty.percent", "core.legal.years"]
)
def test_the_list_of_words_catches_a_legal_parameter(key: str) -> None:
    assert (set(re.split(r"[._]", key)) | set(key.split("."))) & LEGAL_WORDS


def test_every_default_fits_its_own_definition(db: Database) -> None:
    broken = {key for key, d in definitions(db).items() if value_problems(d, d.default_value)}
    assert broken == set()


def test_every_json_schema_uses_only_the_supported_keywords(db: Database) -> None:
    def keywords(schema: dict[str, Any]) -> set[str]:
        inner = [*schema.get("properties", {}).values(), *([schema["items"]] if "items" in schema else [])]
        return set(schema) | {word for s in inner for word in keywords(s)}

    found = {k: keywords(dict(d.json_schema)) for k, d in definitions(db).items() if d.json_schema is not None}
    assert found
    assert {key: words - SCHEMA_KEYWORDS for key, words in found.items() if words - SCHEMA_KEYWORDS} == {}
    # تنظیم JSON بی طرح هر چیزی را می‌پذیرد
    assert set(found) == {k for k, d in definitions(db).items() if d.value_type == "json"}


def test_declared_settings_are_the_rows_of_the_catalogue(db: Database) -> None:
    stored, code = definitions(db), declared()
    assert set(code) <= set(stored)
    for key, spec in code.items():
        row = stored[key]
        levels = frozenset(level.value for level in row.allowed_levels)
        assert (spec.value_type, spec.allowed_levels, spec.write_permission) == (
            row.value_type,
            levels,
            row.write_permission,
        ), key
    undeclared = {key for key in stored if key.startswith("core.") and key not in code}
    assert {key for key in undeclared if not OTHER_AREAS.match(key)} == set()


def test_permissions_of_core_settings_are_declared(db: Database) -> None:
    known = {p.code for p in specs_by_name()["core"].permissions}
    mine = [d for key, d in definitions(db).items() if key in declared() and d.module == "core"]
    needed = {d.write_permission for d in mine} | {d.read_permission for d in mine if d.read_permission}
    assert needed <= known


def test_every_typed_key_in_the_code_has_the_type_of_the_catalogue(db: Database) -> None:
    stored, found = definitions(db), {}
    for info in pkgutil.walk_packages(hesabketab.__path__, "hesabketab."):
        if ".tests" in info.name or info.name.endswith("__main__") or ".migrations" in info.name:
            continue
        for value in vars(importlib.import_module(info.name)).values():
            if isinstance(value, SettingKey):
                found[value.name] = value
    assert "core.numbering.device_window" in stored
    for name, key in found.items():
        assert key.value_type == stored[name].value_type, name
        assert key.dump(key.parse(stored[name].default_value)) == stored[name].default_value
