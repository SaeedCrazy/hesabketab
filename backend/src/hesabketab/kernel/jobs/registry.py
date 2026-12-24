"""فهرست انواع کار این فرایند، از `ModuleSpec.job_kinds` (۰۱ §۵-۶)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import Any

from hesabketab.kernel.jobs.spec import JobSpec
from hesabketab.kernel.modules import ModuleSpec
from hesabketab.kernel.ports import Port, declare_port

__all__ = ["JobRegistry", "UnknownJobKindError", "job_kinds"]


class UnknownJobKindError(LookupError):
    """نوع کار در این فرایند ثبت نیست: نسخهٔ تازه‌تری آن را صف کرده یا ماژولش در این نقش بار نشده است."""

    def __init__(self, kind: str) -> None:
        super().__init__(f"job kind {kind!r} is not registered in this process")
        self.kind = kind


class JobRegistry:
    def __init__(self, specs: Iterable[JobSpec[Any]]) -> None:
        self._specs: dict[str, JobSpec[Any]] = {}
        for spec in specs:
            if self._specs.setdefault(spec.kind, spec) is not spec:
                raise ValueError(f"job kind {spec.kind!r} is registered twice")

    @classmethod
    def from_modules(cls, modules: Iterable[ModuleSpec], resolve: Callable[[str], Any]) -> JobRegistry:
        """`resolve` همان `registry.resolve_ref` است؛ هسته ریشهٔ ترکیب را import نمی‌کند."""
        return cls(_checked(kind, resolve(ref)) for module in modules for kind, ref in module.job_kinds.items())

    def get(self, kind: str) -> JobSpec[Any]:
        try:
            return self._specs[kind]
        except KeyError:
            raise UnknownJobKindError(kind) from None

    def __iter__(self) -> Iterator[JobSpec[Any]]:
        return iter(self._specs.values())

    def __contains__(self, kind: object) -> bool:
        return kind in self._specs

    def by_kind(self) -> Mapping[str, JobSpec[Any]]:
        return dict(self._specs)


def _checked(kind: str, spec: object) -> JobSpec[Any]:
    if not isinstance(spec, JobSpec) or spec.kind != kind:
        raise TypeError(f"ModuleSpec.job_kinds[{kind!r}] does not point to the JobSpec of that kind")
    return spec


# نوع کارهای این نصب؛ سرویس زمان‌بندی صف و سقف تلاش هر نوع را از آن می‌خواند. ماژول core پیاده می‌کند
job_kinds: Port[JobRegistry] = declare_port("job_kinds")
