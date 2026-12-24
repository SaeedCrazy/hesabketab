"""INV-OPS-17: هر رویدادی که سلول با `uplink` می‌فرستد در کاتالوگ صفحهٔ کنترل هست (۰۱ §۵-۷ بند ۷، RV-PLT-07).

صفحهٔ کنترل رویداد ناشناخته را ذخیره می‌کند و نادیده می‌گیرد؛ پس ناهمخوانی دو پایگاه بی‌صدا اثر را گم می‌کند. هر دو
پایگاه این‌جا همان‌اند که migration واقعی می‌سازد.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import chain

import psycopg
import pytest
from tests.support.database import Database

from hesabketab.platform_link.jobs.uplink import SUBSCRIBER
from hesabketab.registry import load_specs

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-OPS-17")]

NAME = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*\.([a-z][a-z0-9_]*|\*)")


@dataclass(frozen=True)
class CatalogRow:
    producer: str
    scope: str


def _covers(pattern: str, event_type: str) -> bool:
    return event_type.startswith(pattern[:-1]) if pattern.endswith("*") else event_type == pattern


def problems(subscriptions: Iterable[str], catalog: Mapping[str, CatalogRow], published: Iterable[str]) -> list[str]:
    """`published` همهٔ نوع‌هایی است که ماژول‌های همین نسخه در `ModuleSpec.publishes` اعلام کرده‌اند."""
    subscriptions = sorted(subscriptions)
    found = [f"bad name: {name}" for name in chain(subscriptions, catalog) if not NAME.fullmatch(name)]
    found += [
        f"producer of {name} is {row.producer}" for name, row in catalog.items() if name.split(".")[0] != row.producer
    ]
    for pattern in subscriptions:
        if not any(_covers(pattern, name) for name in catalog):
            found.append(f"not in the catalogue: {pattern}")
        found += [
            f"published but not in the catalogue: {e}" for e in published if _covers(pattern, e) and e not in catalog
        ]
    # ردیفی که هیچ اشتراکی ندارد هرگز از سلول نمی‌رسد: همان اثر گم‌شده از سوی دیگر (09:CR-PLT-20)
    for name, row in catalog.items():
        if row.scope == "tenant" and not any(_covers(pattern, name) for pattern in subscriptions):
            found.append(f"never sent: {name}")
        if row.scope == "cell" and any(_covers(pattern, name) for pattern in subscriptions):
            found.append(f"cell event with a tenant subscription: {name}")
    return found


@pytest.fixture(scope="module")
def catalog(control_plane_db: tuple[str, str]) -> dict[str, CatalogRow]:
    with psycopg.connect(control_plane_db[1]) as conn:
        rows = conn.execute("SELECT event_type, producer, scope FROM platform.uplink_event_type").fetchall()
    return {name: CatalogRow(producer, scope) for name, producer, scope in rows}


@pytest.fixture
def subscriptions(db: Database) -> list[str]:
    with db.admin() as conn:
        rows = conn.execute("SELECT event_type FROM core.event_subscription WHERE subscriber = %s", (SUBSCRIBER,))
        return [str(name) for (name,) in rows.fetchall()]


def test_every_uplink_subscription_is_cataloged(subscriptions: list[str], catalog: dict[str, CatalogRow]) -> None:
    assert len(subscriptions) >= 9
    assert len(catalog) >= len(subscriptions)
    published = {event for module in load_specs() for event in module.publishes}
    assert problems(subscriptions, catalog, published) == []


def test_no_four_part_event_names(db: Database, subscriptions: list[str], catalog: dict[str, CatalogRow]) -> None:
    """نام‌های uplink دقیقاً سه‌بخشی‌اند. مشترک‌های دیگر `*` و `<module>.*` هم دارند (CHECK جدول)، ولی هیچ نامی چهاربخشی
    نیست: outbox چنین رویدادی را نمی‌پذیرد و اشتراکش هرگز چیزی نمی‌گرفت.
    """
    assert [name for name in chain(subscriptions, catalog) if not NAME.fullmatch(name)] == []
    with db.admin() as conn:
        every = [str(name) for (name,) in conn.execute("SELECT event_type FROM core.event_subscription")]
    assert [name for name in every if len(name.split(".")) > 3] == []


CATALOG = {
    "core.support_access.opened": CatalogRow("core", "tenant"),
    "core.support_access.closed": CatalogRow("core", "tenant"),
    "rules.package.activated": CatalogRow("rules", "cell"),
}
GOOD = ["core.support_access.*"]


def test_the_check_finds_planted_mismatches() -> None:
    assert problems(GOOD, CATALOG, ["core.support_access.opened", "core.job.dead_lettered"]) == []
    assert problems([*GOOD, "core.job.*"], CATALOG, []) == ["not in the catalogue: core.job.*"]
    assert problems(GOOD, CATALOG, ["core.support_access.extended"]) == [
        "published but not in the catalogue: core.support_access.extended"
    ]
    assert problems(["core.support_access.opened"], CATALOG, []) == ["never sent: core.support_access.closed"]
    assert problems([*GOOD, "rules.package.*"], CATALOG, []) == [
        "cell event with a tenant subscription: rules.package.activated"
    ]
    renamed = CATALOG | {"core.support_access.opened": CatalogRow("assistant", "tenant")}
    assert problems(GOOD, renamed, []) == ["producer of core.support_access.opened is assistant"]
    long = CATALOG | {"core.support_access.grant.opened": CatalogRow("core", "tenant")}
    assert problems(GOOD, long, []) == ["bad name: core.support_access.grant.opened"]
