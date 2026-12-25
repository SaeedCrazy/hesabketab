"""API برای مجوز، نقش، دستهٔ اعلان، تنظیم و گام راه‌اندازی فقط کلید می‌دهد و متن در برنامهٔ وب است. این آزمون دو کاتالوگ را
کنار هم می‌گذارد: چیز تازه‌ای در پایگاه داده که در وب متن فارسی و انگلیسی ندارد به کاربر کد نشان می‌دهد."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from tests.support.database import Database
from tests.support.runtime import rows

from hesabketab.registry import load_specs

pytestmark = pytest.mark.db
LOCALES = Path(__file__).resolve().parents[4] / "frontend/packages/i18n/src/locales"
HIDDEN = "core.calendar_display"  # صفحهٔ تنظیمات نشانش نمی‌دهد: وب فقط تقویم شمسی دارد


def _flat(texts: Mapping[str, Any], prefix: str = "") -> Iterator[tuple[str, str]]:
    for name, value in texts.items():
        if isinstance(value, dict):
            yield from _flat(value, f"{prefix}{name}.")
        else:
            yield f"{prefix}{name}", value


def _texts(language: str) -> dict[str, str]:
    files = sorted((LOCALES / language).glob("*.json"))
    assert files
    return {key: text for file in files for key, text in _flat(json.loads(file.read_text()))}


def _column(db: Database, sql: str) -> set[str]:
    return {str(value) for row in rows(db, sql) for value in row.values()}


@pytest.fixture
def expected(db: Database) -> dict[str, set[str]]:
    """پیشوند کلید ← همهٔ کلیدهایی که صفحه‌ها با آن پیشوند می‌سازند."""
    live = "deprecated_at IS NULL"
    settings = rows(db, f"SELECT key, enum_values FROM core.setting_def WHERE module = 'core' AND {live}")
    shown = [row for row in settings if row["key"] != HIDDEN]
    roles = _column(db, "SELECT code FROM core.role_template")
    return {
        "perm.": _column(db, f"SELECT description_key FROM core.permission WHERE {live}"),
        "module.": {f"module.{name}" for name in _column(db, "SELECT DISTINCT module FROM core.permission")},
        "ntf.": _column(db, "SELECT description_key FROM core.notification_category"),
        "role.": {f"role.{code}.{part}" for code in roles for part in ("name", "text")},
        "setting.": {f"setting.{row['key']}.{part}" for row in shown for part in ("title", "hint")}
        | {f"setting.{row['key']}.value.{value}" for row in shown for value in row["enum_values"] or ()},
        "onboarding.": {step.title_key for module in load_specs() for step in module.onboarding_steps},
    }


@pytest.mark.parametrize("language", ["fa", "en"])
def test_every_catalogue_row_has_a_text(expected: dict[str, set[str]], language: str) -> None:
    texts = _texts(language)
    for prefix, keys in expected.items():
        assert keys, prefix  # کاتالوگ خالی یعنی آزمون چیزی را نسنجیده است
        written = {key for key, text in texts.items() if key.startswith(prefix) and text.strip()}
        assert written == keys, f"{language}: missing {sorted(keys - written)}, unused {sorted(written - keys)}"


@pytest.mark.parametrize("language", ["fa", "en"])
def test_every_setup_task_has_a_text(language: str) -> None:
    """کارهای ناتمامی که پاسخ ۴۰۹ فهرست می‌کند؛ `mappingKey` را خود دفتر برای هر کلید بی حساب می‌سازد."""
    tasks = {check.title_key for module in load_specs() for check in module.readiness_checks}
    tasks.add("ledger.setup.mappingKey")
    assert tasks - {key for key, text in _texts(language).items() if text.strip()} == set()


def test_the_two_languages_differ_where_words_do(expected: dict[str, set[str]]) -> None:
    """متن انگلیسی کپی فارسی نیست و برعکس."""
    persian, english = _texts("fa"), _texts("en")
    same = {key for keys in expected.values() for key in keys if persian[key] == english[key]}
    assert same == set()
