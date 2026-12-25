"""ماژول‌های همین فرایند برای سرویسی که قلاب همهٔ آن‌ها را صدا می‌زند (ساخت مستأجر، `.hkx`، نگهداشت، راه‌اندازی).

core نمی‌تواند ماژول بالاتر را import کند؛ ریشهٔ ترکیب (`registry.wire`) شناسنامه‌ها و راه یافتن هر مسیر نقطه‌ای را به
این‌جا می‌دهد. فهرست به ترتیب وابستگی است: قلاب هر ماژول پس از قلاب همهٔ ماژول‌هایی می‌آید که به آن‌ها وابسته است.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from hesabketab.kernel.modules import ModuleSpec, Ref

__all__ = ["InstalledModules", "configure_modules", "in_dependency_order", "installed_modules"]


def in_dependency_order(specs: Iterable[ModuleSpec]) -> tuple[ModuleSpec, ...]:
    """لایه به لایه و درون لایه به ترتیب یال‌ها؛ میان ماژول‌های مستقل به ترتیب نام، پس همیشه یکسان."""
    waiting = sorted(specs, key=lambda s: (s.layer, s.name))
    names = {s.name for s in waiting}
    placed: dict[str, ModuleSpec] = {}
    while waiting:
        ready = next((s for s in waiting if (s.depends_on & names) <= placed.keys()), None)
        if ready is None:
            raise ValueError(f"dependency cycle among {sorted(s.name for s in waiting)}")
        waiting.remove(ready)
        placed[ready.name] = ready
    return tuple(placed.values())


@dataclass(frozen=True, slots=True)
class InstalledModules:
    specs: tuple[ModuleSpec, ...]
    resolve: Callable[[Ref], Any]

    @classmethod
    def of(cls, specs: Iterable[ModuleSpec], resolve: Callable[[Ref], Any]) -> InstalledModules:
        return cls(in_dependency_order(specs), resolve)

    def __iter__(self) -> Iterator[ModuleSpec]:
        return iter(self.specs)

    @property
    def names(self) -> frozenset[str]:
        return frozenset(s.name for s in self.specs)


_current: InstalledModules | None = None


def configure_modules(modules: InstalledModules | None) -> InstalledModules | None:
    """فقط `registry.wire` و آزمون. مقدار پیشین را برمی‌گرداند."""
    global _current
    previous, _current = _current, modules
    return previous


def installed_modules() -> InstalledModules:
    if _current is None:
        raise RuntimeError("the modules of this process are not configured: registry.wire has not run")
    return _current
