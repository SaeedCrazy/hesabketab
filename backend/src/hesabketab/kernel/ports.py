"""درگاه‌هایی که یک ماژول می‌خواهد و ماژول بالاتر پیاده می‌کند (برنامهٔ فاز ۱ §S01).

پیاده‌سازی را ریشهٔ ترکیب (`hesabketab.registry.wire`) از `ModuleSpec.provides` می‌خواند و به درگاه می‌بندد؛ پس ماژول
پایین‌تر هیچ یال importی به بالا ندارد. درگاه بسته‌نشده `core.internal.port_missing` می‌دهد، نه رفتار پیش‌فرض خاموش.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Any, Protocol
from uuid import UUID

from hesabketab.kernel.http.errors import ErrorCode, ProblemError

if TYPE_CHECKING:
    from hesabketab.kernel.db.uow import UnitOfWork

__all__ = [
    "PORTS",
    "DimensionLabel",
    "DimensionLabelProvider",
    "EntitlementGate",
    "FiscalYearLookup",
    "FiscalYearRef",
    "Port",
    "declare_port",
    "dimension_label_provider",
    "entitlement_gate",
    "fiscal_year_lookup",
]


@dataclass(frozen=True, slots=True)
class FiscalYearRef:
    id: UUID
    company_id: UUID
    code: str
    name: str
    start_date: date
    end_date: date
    base_currency: str


@dataclass(frozen=True, slots=True)
class DimensionLabel:
    code: str
    name: str


class FiscalYearLookup(Protocol):
    """ledger پیاده می‌کند؛ شماره‌گذاری core برای کلید `fy:<id>` می‌خواند."""

    async def for_date(self, uow: UnitOfWork, company_id: UUID, d: date) -> FiscalYearRef | None: ...


class DimensionLabelProvider(Protocol):
    """ماژول صاحب موجودیت (مثل parties) کد و نام مقدار بُعد را می‌دهد؛ ledger می‌خواند."""

    source_module: str

    async def label(self, uow: UnitOfWork, entity_id: UUID) -> DimensionLabel | None: ...


class EntitlementGate(Protocol):
    """حق استفادهٔ مستأجر از `core.tenant_entitlement` (core tenancy پیاده می‌کند)."""

    async def require_module(self, uow: UnitOfWork, module: str) -> None: ...

    async def limit(self, uow: UnitOfWork, key: str) -> int | None: ...


class Port[P]:
    """جای یک پیاده‌سازی، یا یکی برای هر `key` وقتی چند ماژول فراهمش می‌کنند."""

    def __init__(self, name: str, *, key: str | None = None) -> None:
        self.name = name
        self._key = key
        self._bound: dict[str, P] = {}

    def bind(self, implementation: P) -> None:
        slot = getattr(implementation, self._key) if self._key else ""
        if slot in self._bound:
            raise RuntimeError(f"port {self.name} is already bound{f' for {slot!r}' if slot else ''}")
        self._bound[slot] = implementation

    def clear(self) -> None:
        self._bound.clear()

    def bound(self, key: str = "") -> P | None:
        """پیاده‌سازی، یا None اگر این فرایند ندارد؛ برای گزارشی که نباید خطا شود."""
        return self._bound.get(key)

    def get(self, key: str = "") -> P:
        try:
            return self._bound[key]
        except KeyError:
            name = f"{self.name}.{key}" if key else self.name
            raise ProblemError(ErrorCode.INTERNAL_PORT_MISSING, params={"port": name}) from None


# نام درگاه در ModuleSpec.provides ← درگاه (authorizer در kernel.http.authorizer است و پیش‌فرض آن منع است)
PORTS: dict[str, Port[Any]] = {}


def declare_port[P](name: str, *, key: str | None = None) -> Port[P]:
    """تنها راه ساختن درگاه: `x: Port[X] = declare_port("x")`، کنار Protocol خودش، این‌جا یا در فایل هسته‌ای مصرف‌کننده.

    ماژول فراهم‌کننده خود درگاه را import می‌کند و `provides={x.name: "..."}` می‌نویسد؛ پس `registry.wire` آن را می‌شناسد.
    """
    if name in PORTS:
        raise ValueError(f"port {name!r} is already declared")  # وگرنه دو Protocol بی‌خبر یک جا را شریک می‌شدند
    port: Port[P] = Port(name, key=key)
    PORTS[name] = port
    return port


fiscal_year_lookup: Port[FiscalYearLookup] = declare_port("fiscal_year_lookup")
entitlement_gate: Port[EntitlementGate] = declare_port("entitlement_gate")
dimension_label_provider: Port[DimensionLabelProvider] = declare_port("dimension_label_provider", key="source_module")
