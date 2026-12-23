"""مجوزهای `ModuleSpec` همان کاتالوگ `core.permission` و قالب‌های نقش پایگاه داده‌اند (INV-ARCH-13، بخش کاتالوگ)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
from tests.support.database import Database
from tests.support.declared import permission_problems

from hesabketab.kernel.modules import ModuleSpec, PermissionSpec, validate_specs
from hesabketab.registry import load_specs

pytestmark = pytest.mark.db
CORE = ModuleSpec(name="core", schema="core", layer=0, depends_on=frozenset())


@pytest.fixture
def conn(db: Database) -> Iterator[psycopg.Connection[Any]]:
    with db.admin() as connection:
        yield connection


def spec(*permissions: PermissionSpec, **grants: tuple[str, ...]) -> ModuleSpec:
    return ModuleSpec(
        name="core",
        schema="core",
        layer=0,
        depends_on=frozenset(),
        permissions=permissions,
        role_template_grants=grants,
    )


@pytest.mark.inv("INV-ARCH-13")
def test_module_permissions_exist_in_catalog(conn: psycopg.Connection[Any]) -> None:
    assert permission_problems(conn, load_specs()) == []


@pytest.mark.inv("INV-ARCH-13")
def test_a_wrong_declaration_is_found(conn: psycopg.Connection[Any]) -> None:
    row = conn.execute(
        "SELECT description_key, risk, scope_dimensions, allow_service_account, allow_impersonation_write"
        "  FROM core.permission WHERE code = 'core.member.manage'"
    ).fetchone()
    assert row is not None
    exact = PermissionSpec("core.member.manage", row[0], row[1], frozenset(row[2]), row[3], row[4])
    assert permission_problems(conn, [spec(exact, owner=(), admin=("core.member.manage",))]) == []

    other_risk = "normal" if row[1] != "normal" else "critical"
    wrong = PermissionSpec("core.member.manage", row[0], other_risk, frozenset(row[2]), row[3], row[4])  # type: ignore[arg-type]
    unknown = PermissionSpec("core.member.promote", "k")
    problems = permission_problems(conn, [spec(wrong, unknown, cashier=("core.member.manage",), nobody=("core.x.y",))])
    assert len(problems) == 4
    assert "core.permission has" in problems[0]
    assert problems[1:] == [
        "core: core.member.promote is not in core.permission",
        "core: role template cashier has no core.member.manage",
        "core: role template nobody has no core.x.y",
    ]


def test_every_catalog_code_is_a_valid_declaration(conn: psycopg.Connection[Any]) -> None:
    """الگوی مجوز در کد هیچ ردیف موجود پایگاه داده را رد نمی‌کند، پس هر ماژول می‌تواند مجوزهایش را اعلام کند."""
    by_module: dict[str, list[PermissionSpec]] = {}
    for code, module, key in conn.execute("SELECT code, module, description_key FROM core.permission"):
        by_module.setdefault(module, []).append(PermissionSpec(code, key))
    assert set(by_module) <= {s.name for s in load_specs()}
    validate_specs(
        ModuleSpec(name=name, schema=name, layer=0, depends_on=frozenset(), permissions=tuple(permissions))
        for name, permissions in by_module.items()
    )
