"""درگاه‌ها، مجوزسنج پیش‌فرض و سیم‌کشی فرایند از `ModuleSpec.provides` (برنامهٔ فاز ۱ §S01)."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from types import ModuleType
from typing import Any
from uuid import UUID

import pytest
from tests.support.authz import AllowPermissions
from tests.support.doubles import fake_uow
from tests.support.problems import raises_problem

from hesabketab.kernel import ports
from hesabketab.kernel.db.guc import check_guc
from hesabketab.kernel.http.authorizer import (
    DenyAll,
    ScopeFilter,
    ScopeRef,
    configure_authorizer,
    current_authorizer,
)
from hesabketab.kernel.http.errors import ErrorCode
from hesabketab.kernel.modules import GucSpec, ModuleSpec, ModuleSpecError, validate_specs
from hesabketab.registry import load_specs, resolve_ref, wire

A, B = UUID(int=1), UUID(int=2)


class Labels:
    def __init__(self, source_module: str) -> None:
        self.source_module = source_module

    async def label(self, uow: object, entity_id: UUID) -> ports.DimensionLabel | None:
        return ports.DimensionLabel(code=self.source_module, name=str(entity_id))


class Gate:
    async def require_module(self, uow: object, module: str) -> None: ...

    async def limit(self, uow: object, key: str) -> int | None:
        return 3


class Open(AllowPermissions):
    def __init__(self) -> None:
        super().__init__({"core.member.read"})


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    """یک ماژول ساختگی `hesabketab.probe.adapters` با پیاده‌سازی درگاه‌ها؛ پس از آزمون سیم‌کشی واقعی برمی‌گردد."""
    module: Any = ModuleType("hesabketab.probe.adapters")
    module.gate = Gate
    module.labels = lambda: Labels("probe")
    module.authorizer = Open
    monkeypatch.setitem(sys.modules, module.__name__, module)
    previous = current_authorizer()
    yield module.__name__
    wire(())
    configure_authorizer(previous)


def spec(name: str, **fields: Any) -> ModuleSpec:
    return ModuleSpec(name=name, schema=name, layer=0, depends_on=frozenset(), **fields)


def test_an_unbound_port_is_an_internal_error() -> None:
    port: ports.Port[Labels] = ports.Port("labels", key="source_module")
    with raises_problem(ErrorCode.INTERNAL_PORT_MISSING) as caught:
        port.get("parties")
    assert caught.value.params == {"port": "labels.parties"}
    port.bind(Labels("parties"))
    port.bind(Labels("catalog"))
    assert port.get("catalog").source_module == "catalog"
    with pytest.raises(RuntimeError, match="already bound for 'parties'"):
        port.bind(Labels("parties"))
    single: ports.Port[Gate] = ports.Port("gate")
    single.bind(Gate())
    with pytest.raises(RuntimeError, match=r"gate is already bound$"):
        single.bind(Gate())


def test_a_port_name_is_declared_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """دو Protocol با یک نام یک پیاده‌سازی را شریک می‌شدند؛ همین در import خطاست."""
    monkeypatch.setattr(ports, "PORTS", dict(ports.PORTS))
    probe: ports.Port[Gate] = ports.declare_port("probe_gate")
    assert ports.PORTS["probe_gate"] is probe
    with pytest.raises(ValueError, match="'probe_gate' is already declared"):
        ports.declare_port("probe_gate")


async def test_wire_binds_what_modules_provide(provider: str) -> None:
    provides = {n: f"{provider}:{n}" for n in ("authorizer",)} | {
        "entitlement_gate": f"{provider}:gate",
        "dimension_label_provider": f"{provider}:labels",
    }
    probe = spec("probe", provides=provides, gucs=(GucSpec("hk.probe", "on"),))
    validate_specs([probe])
    for _ in range(2):  # سیم‌کشی دوباره جایگزین کامل است
        wire([probe])
    check_guc("hk.probe", "on")
    assert await ports.entitlement_gate.get().limit(fake_uow(), "companies") == 3
    assert (await ports.dimension_label_provider.get("probe").label(fake_uow(), A)) is not None
    await current_authorizer().require(fake_uow(), "core.member.read", ScopeRef())
    wire([])
    assert isinstance(current_authorizer(), DenyAll)
    with raises_problem(ErrorCode.INTERNAL_PORT_MISSING):
        ports.entitlement_gate.get()


def test_wire_refuses_ambiguous_or_unknown_providers(provider: str) -> None:
    first = spec("probe", provides={"authorizer": f"{provider}:authorizer"})
    with pytest.raises(ModuleSpecError, match="more than one module provides the authorizer"):
        wire([first, spec("other", provides={"authorizer": f"{provider}:authorizer"})])
    with pytest.raises(ModuleSpecError, match="unknown port 'clock'"):
        wire([spec("probe", provides={"clock": f"{provider}:gate"})])


async def test_a_module_binds_several_implementations_of_a_keyed_port(
    provider: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    module: Any = sys.modules[provider]
    monkeypatch.setattr(module, "journals", lambda: Labels("probe.journal"), raising=False)
    wire([spec("probe", provides={"dimension_label_provider": (f"{provider}:labels", f"{provider}:journals")})])
    for key in ("probe", "probe.journal"):
        assert (await ports.dimension_label_provider.get(key).label(fake_uow(), A)) is not None
    twice = (f"{provider}:gate", f"{provider}:gate")
    with pytest.raises(RuntimeError, match="entitlement_gate is already bound"):
        wire([spec("probe", provides={"entitlement_gate": twice})])


def test_real_modules_can_be_wired(provider: str) -> None:
    wire(load_specs())
    assert resolve_ref(f"{provider}:gate") is Gate


async def test_everything_is_denied_by_default() -> None:
    with raises_problem(ErrorCode.AUTH_FORBIDDEN):
        await DenyAll().require(fake_uow(), "core.member.read", ScopeRef())
    with raises_problem(ErrorCode.AUTH_FORBIDDEN):
        await DenyAll().scope_filter(fake_uow(), "core.member.read")


def test_scope_filter_is_fail_closed() -> None:
    assert ScopeFilter.unrestricted().is_unrestricted
    assert ScopeFilter.unrestricted().allows(ScopeRef())
    limited = ScopeFilter(grants=({"company_id": frozenset({A})}, {"branch_id": frozenset({B})}))
    assert not limited.is_unrestricted
    assert limited.allows(ScopeRef(company_id=A))
    assert limited.allows(ScopeRef(company_id=B, branch_id=B))
    assert not limited.allows(ScopeRef(company_id=B, branch_id=A))
    assert not limited.allows(ScopeRef())  # بُعد ناگفته برای انتساب محدود رد است
    assert not ScopeFilter(grants=()).allows(ScopeRef(company_id=A))


async def test_the_test_authorizer_behaves_like_a_real_one() -> None:
    authorizer = AllowPermissions({"core.member.read"}, scopes={"company_id": {A}})
    await authorizer.require(fake_uow(), "core.member.read", ScopeRef(company_id=A))
    assert (await authorizer.scope_filter(fake_uow(), "core.member.read")).allows(ScopeRef(company_id=A))
    for permission, scope in (("core.member.read", ScopeRef(company_id=B)), ("core.member.manage", ScopeRef())):
        with raises_problem(ErrorCode.AUTH_FORBIDDEN):
            await authorizer.require(fake_uow(), permission, scope)
    with raises_problem(ErrorCode.AUTH_FORBIDDEN):
        await authorizer.scope_filter(fake_uow(), "core.member.manage")
