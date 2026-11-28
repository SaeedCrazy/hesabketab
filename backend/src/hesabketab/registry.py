"""کشف `ModuleSpec`ها (ریشهٔ ترکیب؛ ۰۱ §۵-۳).

هر زیربستهٔ `hesabketab` که `SPEC` دارد یک ماژول است؛ `kernel`، `contracts` و ماژول‌های ریشهٔ ترکیب (`app`، `cli`،
`registry`) ماژول نیستند. import پویاست تا هیچ یال importی از ریشهٔ ترکیب به ماژول‌ها در گراف import-linter نیاید و
افزودن ماژول تازه فقط با افزودن بسته‌اش (و ردیف `core.module_registry()` و ADR) ممکن باشد.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Mapping
from functools import cache

import hesabketab
from hesabketab.kernel.modules import ModuleSpec, Plane, validate_specs

__all__ = ["NON_MODULE_PACKAGES", "load_specs", "registry_view", "specs_by_name"]

NON_MODULE_PACKAGES: frozenset[str] = frozenset({"kernel", "contracts"})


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


def registry_view(specs: tuple[ModuleSpec, ...] | None = None) -> dict[str, tuple[int, frozenset[str]]]:
    """نمای قابل‌مقایسه با `core.module_registry()` (INV-ARCH-09، RV-ARCH-08).

    فقط ماژول‌های صفحهٔ داده که اسکیما دارند؛ `depends_on` محدود به ماژول‌های دارای اسکیما (وابستگی به ماژول
    بی‌اسکیما مثل `integrations` فقط در `ModuleSpec` است).
    """
    chosen = specs if specs is not None else load_specs()
    with_schema = {s.name for s in chosen if s.plane is Plane.DATA and s.schema is not None}
    return {s.name: (s.layer, frozenset(s.depends_on & with_schema)) for s in chosen if s.name in with_schema}
