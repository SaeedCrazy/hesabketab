"""کشف `ModuleSpec`ها و سیم‌کشی فرایند (ریشهٔ ترکیب؛ ۰۱ §۵-۳).

هر زیربستهٔ `hesabketab` که `SPEC` دارد یک ماژول است؛ `kernel`، `contracts` و ریشهٔ ترکیب (`app`، `cli`،
`registry`) ماژول نیستند. import پویاست تا هیچ یال importی از ریشهٔ ترکیب به ماژول‌ها در گراف import-linter نیاید و
افزودن ماژول تازه فقط با افزودن بسته‌اش (و ردیف `core.module_registry()` و ADR) ممکن باشد. `wire` یک بار در آغاز هر
فرایند (API، worker، CLI) اجرا می‌شود و آنچه kernel از ماژول‌ها لازم دارد را به آن می‌دهد.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Iterable, Mapping
from functools import cache
from typing import Any

import hesabketab
from hesabketab.kernel.db.guc import configure_gucs
from hesabketab.kernel.http.authorizer import DenyAll, configure_authorizer
from hesabketab.kernel.installed import InstalledModules, configure_modules
from hesabketab.kernel.modules import ModuleSpec, ModuleSpecError, Plane, validate_specs
from hesabketab.kernel.ports import PORTS

__all__ = ["NON_MODULE_PACKAGES", "load_specs", "registry_view", "resolve_ref", "specs_by_name", "wire"]

NON_MODULE_PACKAGES: frozenset[str] = frozenset({"kernel", "contracts", "cli"})
AUTHORIZER_PORT = "authorizer"


@cache
def load_specs() -> tuple[ModuleSpec, ...]:
    specs: list[ModuleSpec] = []
    for info in sorted(pkgutil.iter_modules(hesabketab.__path__), key=lambda i: i.name):
        if not info.ispkg or info.name in NON_MODULE_PACKAGES:
            continue
        module = importlib.import_module(f"hesabketab.{info.name}")
        spec = getattr(module, "SPEC", None)
        if not isinstance(spec, ModuleSpec):
            raise TypeError(f"package hesabketab.{info.name} has no SPEC: ModuleSpec")
        if spec.name != info.name:
            raise ValueError(f"hesabketab.{info.name}.SPEC.name is {spec.name!r}")
        specs.append(spec)
    validate_specs(specs)
    return tuple(specs)


def specs_by_name() -> Mapping[str, ModuleSpec]:
    return {s.name: s for s in load_specs()}


def resolve_ref(ref: str) -> Any:
    """شیء یک مسیر نقطه‌ای `"package.module:attribute"` از `ModuleSpec`."""
    module_name, _, attribute = ref.partition(":")
    return getattr(importlib.import_module(module_name), attribute)


def wire(specs: Iterable[ModuleSpec]) -> None:
    """رجیستری GUC، درگاه‌های `kernel.ports` و مجوزسنج را از `specs` پر می‌کند؛ هر بار جایگزین کامل.

    بی فراهم‌کنندهٔ `authorizer` همه‌چیز منع می‌ماند (`DenyAll`).
    """
    chosen = tuple(specs)
    configure_modules(InstalledModules.of(chosen, resolve_ref))
    configure_gucs(guc for spec in chosen for guc in spec.gucs)
    for port in PORTS.values():
        port.clear()
    authorizers = []
    for spec in chosen:
        for name, ref in spec.provided():
            if name == AUTHORIZER_PORT:
                authorizers.append(resolve_ref(ref)())
            elif name in PORTS:
                PORTS[name].bind(resolve_ref(ref)())
            else:
                raise ModuleSpecError(f"{spec.name}: provides unknown port {name!r}")
    if len(authorizers) > 1:
        raise ModuleSpecError("more than one module provides the authorizer")
    configure_authorizer(authorizers[0] if authorizers else DenyAll())


def registry_view(specs: tuple[ModuleSpec, ...] | None = None) -> dict[str, tuple[int, frozenset[str]]]:
    """نمای قابل‌مقایسه با `core.module_registry()` (INV-ARCH-09، RV-ARCH-08).

    فقط ماژول‌های صفحهٔ داده که اسکیما دارند؛ `depends_on` محدود به ماژول‌های دارای اسکیما (وابستگی به ماژول
    بی‌اسکیما مثل `integrations` فقط در `ModuleSpec` است).
    """
    chosen = specs if specs is not None else load_specs()
    with_schema = {s.name for s in chosen if s.plane is Plane.DATA and s.schema is not None}
    return {s.name: (s.layer, frozenset(s.depends_on & with_schema)) for s in chosen if s.name in with_schema}
