"""قالب‌های اعلان در کد و پایگاه داده یکی هستند و هر خبر درون‌برنامه متن فارسی و انگلیسی دارد."""

from __future__ import annotations

import re

import pytest
from tests.support.database import Database
from tests.support.runtime import rows

from hesabketab.registry import load_specs

pytestmark = pytest.mark.db
_NAMED = re.compile(r"\{(\w+)\}")


def test_the_templates_of_the_program_are_the_rows_of_the_database(db: Database) -> None:
    """متغیری که فقط یکی از دو سو می‌شناسد، اعلان را هنگام ارسال می‌شکند؛ این‌جا زودتر دیده می‌شود."""
    specs = {(t.code, str(t.channel)): t for module in load_specs() for t in module.notification_templates}
    owners = {code.split(".")[0] for code, _ in specs}
    stored: dict[tuple[str, str], dict[str, set[str]]] = {}
    for row in rows(db, "SELECT * FROM core.notification_template_def"):
        if row["code"].split(".")[0] not in owners:
            continue  # قالب ماژولی که هنوز ساخته نشده است
        where = (row["code"], row["channel"])
        assert where in specs, where
        assert row["category"] == specs[where].category, where
        stored.setdefault(where, {})[row["locale"]] = set(row["variables"])
        used = set(_NAMED.findall((row["subject"] or "") + row["body"]))
        assert used <= set(row["variables"]), (where, row["locale"])
    assert stored.keys() == specs.keys()
    for where, by_locale in stored.items():
        if where[1] == "in_app":
            assert by_locale.keys() == {"fa-IR", "en-US"}, where
        for locale, variables in by_locale.items():
            assert variables == set(specs[where].variables), (where, locale)
