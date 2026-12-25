"""`ModuleSpec` و اعتبارسنجی DAG (۰۱ §۵-۱، §۵-۳؛ `hk lint modules`)."""

from __future__ import annotations

import dataclasses
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hesabketab.kernel.modules import (
    GucSpec,
    ModuleSpec,
    ModuleSpecError,
    NotificationCategorySpec,
    OnboardingStepSpec,
    PermissionSpec,
    Plane,
    PrintModelSpec,
    ReadinessCheckSpec,
    Role,
    SettingSpec,
    SpecFragment,
    SubscriptionSpec,
    compose_spec,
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
        pytest.param(
            [ModuleSpec(name="odd", schema="other", layer=4, depends_on=frozenset())],
            "schema must equal",
            id="schema-name",
        ),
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


# ---------------------------------------------------------------- تکه‌های _spec/<area>.py (برنامهٔ فاز ۱ §۱.۲)

Package = Callable[[dict[str, str]], str]


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Package:
    """بستهٔ موقت `probe` با فایل‌های `_spec` داده‌شده؛ نام بسته برمی‌گردد."""

    def build(fragments: dict[str, str]) -> str:
        root = tmp_path / "probe"
        (root / "_spec").mkdir(parents=True)
        (root / "__init__.py").touch()
        (root / "_spec" / "__init__.py").touch()
        for area, body in fragments.items():
            (root / "_spec" / f"{area}.py").write_text(
                f"from hesabketab.kernel.modules import *\n{body}\n", encoding="utf-8"
            )
        monkeypatch.syspath_prepend(str(tmp_path))
        for name in [n for n in sys.modules if n.split(".")[0] == "probe"]:
            monkeypatch.delitem(sys.modules, name)
        return "probe"

    return build


def _compose(package: str) -> ModuleSpec:
    return compose_spec(package, schema=None, layer=4, depends_on=frozenset(), enabled_in_roles=frozenset({Role.API}))


def test_fragments_merge_by_field_kind(package: Package) -> None:
    spec = _compose(
        package(
            {
                "b_accounts": "FRAGMENT = SpecFragment(permissions=(PermissionSpec('probe.b.read', 'k'),),"
                " publishes=frozenset({'probe.b.made'}), job_kinds={'probe.b.run': 'r1'},"
                " role_template_grants={'admin': ('probe.b.read',)})",
                "a_first": "FRAGMENT = SpecFragment(permissions=(PermissionSpec('probe.a.read', 'k'),),"
                " publishes=frozenset({'probe.a.made'}), job_kinds={'probe.a.run': 'r2'}, import_hook='h',"
                " role_template_grants={'admin': ('probe.a.read',), 'auditor': ('probe.a.read',)})",
                "empty": "FRAGMENT = SpecFragment()",
            }
        )
    )
    assert [p.code for p in spec.permissions] == ["probe.a.read", "probe.b.read"]  # ترتیب نام فایل
    assert spec.publishes == {"probe.a.made", "probe.b.made"}
    assert spec.job_kinds == {"probe.a.run": "r2", "probe.b.run": "r1"}
    assert spec.role_template_grants == {"admin": ("probe.a.read", "probe.b.read"), "auditor": ("probe.a.read",)}
    assert (spec.import_hook, spec.on_company_created, spec.routers) == ("h", None, ())
    assert (spec.name, spec.layer, spec.enabled_in_roles) == ("probe", 4, frozenset({Role.API}))


@pytest.mark.parametrize(
    ("first", "second", "message"),
    [
        ("SpecFragment(import_hook='a')", "SpecFragment(import_hook='b')", "import_hook is defined by two fragments"),
        ("SpecFragment(job_kinds={'k': 'a'})", "SpecFragment(job_kinds={'k': 'b'})", r"job_kinds\['k'\] is defined"),
        (
            "SpecFragment(provides={'p': 'a'})",
            "SpecFragment(provides={'p': 'b'})",
            r"provides\['p'\] is defined by two",
        ),
        ("SpecFragment(provides={'p': 'a'})", "SpecFragment(provides={'p': ('b',)})", r"provides\['p'\] is defined by"),
        ("SpecFragment()", "None", "probe._spec.second has no FRAGMENT"),
    ],
)
def test_fragments_never_override_each_other(package: Package, first: str, second: str, message: str) -> None:
    name = package({"first": f"FRAGMENT = {first}", "second": f"FRAGMENT = {second}"})
    with pytest.raises(ModuleSpecError, match=message):
        _compose(name)


def test_areas_share_a_keyed_port(package: Package) -> None:
    """هر ناحیه گیرندهٔ تأیید سند خودش را می‌آورد؛ هیچ‌کدام دیگری را پاک نمی‌کند."""
    spec = _compose(
        package(
            {
                "master": "FRAGMENT = SpecFragment(provides={'approval_handler': ('m',), 'clock': 'c'})",
                "posting": "FRAGMENT = SpecFragment(provides={'approval_handler': ('p', 'q')})",
            }
        )
    )
    assert sorted(spec.provided()) == [
        ("approval_handler", "m"), ("approval_handler", "p"), ("approval_handler", "q"), ("clock", "c"),
    ]  # fmt: skip
    assert set(spec.refs()) == {"m", "p", "q", "c"}


def test_a_module_without_fragments_is_valid(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "bare").mkdir()
    (tmp_path / "bare" / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    spec = _compose("bare")
    assert [getattr(spec, f.name) for f in dataclasses.fields(SpecFragment)] == [
        getattr(SpecFragment(), f.name) for f in dataclasses.fields(SpecFragment)
    ]


READ = PermissionSpec("ledger.x.read", "k")
LINK = "/setup"


def _print_model(code: str = "ledger.voucher", model: str = "hesabketab.ledger.app.print:Voucher") -> PrintModelSpec:
    return PrintModelSpec(code, model, frozenset({"a4", "a5"}), "ledger.x.read", "k")


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"permissions": (PermissionSpec("ledger.read", "k"),)}, "invalid permission code"),
        ({"role_template_grants": {"admin": ("Ledger.x.read",)}}, "invalid permission code"),
        ({"permissions": (READ, READ)}, "permission .* declared twice"),
        ({"publishes": frozenset({"core.journal.posted"})}, "event 'core.journal.posted' is outside its namespace"),
        ({"job_kinds": {"core.x.run": "hesabketab.ledger.jobs:X"}}, "job kind 'core.x.run' is outside its namespace"),
        (
            {"settings": (SettingSpec("core.x", "int", frozenset({"tenant"}), "core.setting.manage"),)},
            "setting 'core.x' is outside its namespace",
        ),
        (
            {"notification_categories": (NotificationCategorySpec("core.alert", frozenset({"sms"}), "k"),)},
            "notification category 'core.alert' is outside",
        ),
        ({"print_models": (_print_model("core.voucher"),)}, "print model 'core.voucher' is outside its namespace"),
        ({"print_models": (_print_model(), _print_model())}, "print model .* declared twice"),
        ({"print_models": (_print_model(model="hesabketab.core.app.x:Y"),)}, "not a dotted path inside the module"),
        ({"routers": ("hesabketab.core.http.x:router",)}, "not a dotted path inside the module"),
        ({"import_hook": "hesabketab.ledger.infra.x"}, "not a dotted path inside the module"),
        (
            {
                "event_subscriptions": (
                    SubscriptionSpec("s", frozenset({"core.a.b"}), ordered=True, handler="hesabketab.core.jobs:x"),
                )
            },
            "not a dotted path inside the module",
        ),
        ({"onboarding_steps": (OnboardingStepSpec("a", "k", "x:y", LINK),)}, "not a dotted path"),
        ({"readiness_checks": (ReadinessCheckSpec("a", "k", "x:y", LINK),)}, "not a dotted path"),
        ({"provides": {"authorizer": "hesabketab.core.infra.authz:A"}}, "not a dotted path"),
        ({"provides": {"labels": ("hesabketab.ledger.api.x:A", "nowhere:B")}}, "'nowhere:B' is not a dotted path"),
    ],
)
def test_wrong_declarations_are_rejected(fields: dict[str, Any], message: str) -> None:
    ledger = dataclasses.replace(BASE[2], **fields)
    with pytest.raises(ModuleSpecError, match=message):
        validate_specs([*BASE[:2], ledger])


def test_a_print_model_is_part_of_the_spec() -> None:
    """۰۲ §۵.۱۸: `print_models` با بقیهٔ فیلدهای ModuleSpec از تکه‌ها جمع می‌شود و مسیر مدلش سنجیده می‌شود."""
    ledger = dataclasses.replace(BASE[2], print_models=(_print_model(),))
    validate_specs([*BASE[:2], ledger])
    assert list(ledger.refs()) == ["hesabketab.ledger.app.print:Voucher"]
    assert SpecFragment().print_models == ()


def test_a_guc_has_one_owner() -> None:
    guc = (GucSpec("hk.redenomination", "on|off"),)
    core, ledger = dataclasses.replace(BASE[1], gucs=guc), dataclasses.replace(BASE[2], gucs=guc)
    validate_specs([BASE[0], BASE[1], ledger])
    with pytest.raises(ModuleSpecError, match=r"GUC hk\.redenomination is owned by both core and ledger"):
        validate_specs([BASE[0], core, ledger])


def test_risky_permissions_are_sensitive() -> None:
    assert not READ.sensitive
    assert dataclasses.replace(READ, risk="critical").sensitive
