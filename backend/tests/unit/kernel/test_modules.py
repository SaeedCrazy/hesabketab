"""`ModuleSpec` و اعتبارسنجی DAG (۰۱ §۵-۱، §۵-۳؛ `hk lint modules`)."""

from __future__ import annotations

import dataclasses

import pytest

from hesabketab.kernel.modules import (
    ModuleSpec,
    ModuleSpecError,
    PermissionSpec,
    Plane,
    Role,
    sublayers,
    validate_specs,
)
from hesabketab.registry import load_specs, specs_by_name

L0_TO_L6 = {
    "ref", "core", "integrations", "platform_link", "rules", "parties", "catalog", "ledger", "inventory", "treasury",
    "tax", "assets", "sales", "purchase", "payroll", "pos",
}  # fmt: skip


def test_real_specs_are_valid_and_complete() -> None:
    names = {s.name for s in load_specs()}
    assert names == L0_TO_L6 | {"reports", "migration", "packs", "assistant", "edge", "platform"}


def test_dependency_columns_match_design_table() -> None:
    """ستون «وابستگی مجاز» ۰۱ §۵-۱ (فهرست کامل، نه بستار گذرا)."""
    s = specs_by_name()
    assert s["pos"].depends_on == {
        "core", "ref", "rules", "parties", "catalog", "inventory", "treasury", "tax", "sales", "integrations",
    }  # fmt: skip
    assert "ledger" not in s["pos"].depends_on  # 06 INV-POS-14
    assert s["treasury"].depends_on == {"core", "ref", "rules", "parties", "ledger", "tax", "integrations"}
    assert s["catalog"].depends_on == {"core", "ref", "rules", "parties"}  # 04:CR-01
    assert s["sales"].depends_on == (L0_TO_L6 - {"assets", "sales", "purchase", "payroll", "pos"})
    assert s["reports"].depends_on == L0_TO_L6
    assert s["migration"].depends_on == L0_TO_L6
    assert s["packs"].depends_on == L0_TO_L6 | {"reports"}
    assert s["assistant"].depends_on == L0_TO_L6 | {"reports", "migration", "packs"}
    assert s["edge"].depends_on == {"core", "catalog", "pos"}
    assert s["platform"].depends_on == frozenset()
    assert s["platform"].plane is Plane.CONTROL


def test_edge_role_never_loads_posting_modules() -> None:
    """INV-EDGE-01: نقش edge ماژول‌های ثبت دفتر کل، فروش، مالیات و حقوق را بار نمی‌کند."""
    loaded = {s.name for s in load_specs() if Role.EDGE in s.enabled_in_roles}
    assert loaded.isdisjoint({"ledger", "sales", "tax", "payroll"})
    assert {"core", "catalog", "pos", "edge"} <= loaded


def test_sublayers_split_declared_same_layer_edges() -> None:
    specs = load_specs()
    assert sublayers(specs, 0) == [["core"], ["ref"]]
    assert sublayers(specs, 2) == [["catalog"], ["parties"]]
    assert sublayers(specs, 4) == [["treasury"], ["assets", "inventory", "tax"]]
    assert sublayers(specs, 5) == [["payroll", "purchase", "sales"]]
    assert sublayers(specs, 7) == [["packs"], ["migration", "reports"]]


def _spec(name: str, layer: int, deps: set[str], **kw: object) -> ModuleSpec:
    return ModuleSpec(name=name, schema=name, layer=layer, depends_on=frozenset(deps), **kw)  # type: ignore[arg-type]


BASE = [_spec("ref", 0, set()), _spec("core", 0, {"ref"}), _spec("ledger", 3, {"core", "ref"})]


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        pytest.param([_spec("upward", 1, {"ledger"})], "depends upward", id="upward"),
        pytest.param([_spec("a", 2, {"b"}), _spec("b", 2, {"a"})], "cycle", id="same-layer-cycle"),
        pytest.param([_spec("ghost", 4, {"nowhere"})], "unknown dependency", id="unknown"),
        pytest.param([_spec("selfish", 4, {"selfish"})], "depends on itself", id="self"),
        pytest.param([_spec("ref", 0, set())], "duplicate", id="duplicate"),
        pytest.param([ModuleSpec("odd", "other", 4, frozenset())], "schema must equal", id="schema-name"),
        pytest.param([_spec("Bad-Name", 4, set())], "invalid module name", id="name"),
        pytest.param(
            [_spec("platform", 0, {"core"}, plane=Plane.CONTROL)], "control-plane module", id="control-plane-dep"
        ),
        pytest.param([_spec("cp", 0, set(), plane=Plane.CONTROL), _spec("dp", 4, {"cp"})], "cross-plane", id="cross"),
        pytest.param([_spec("w", 4, set(), enabled_in_roles=frozenset({Role.PLATFORM_API}))], "roles", id="roles"),
        pytest.param(
            [_spec("perm", 4, set(), permissions=(PermissionSpec("ledger.journal.post", "k"),))],
            "permission",
            id="foreign-permission",
        ),
    ],
)
def test_validate_specs_rejects(extra: list[ModuleSpec], message: str) -> None:
    with pytest.raises(ModuleSpecError, match=message):
        validate_specs([*BASE, *extra])


def test_spec_is_immutable() -> None:
    with pytest.raises(dataclasses.FrozenInstanceError):
        load_specs()[0].layer = 9  # type: ignore[misc]
