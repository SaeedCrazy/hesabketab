"""درگاه مسیریابی مستأجر (برنامهٔ فاز ۱ §S02؛ ۰۱ §۵-۱۱).

`TenantRouter` میزبان درخواست را فقط از دادهٔ محلی این فرایند (نمای امضاشده) به مستأجر می‌رساند و هرگز از صفحهٔ کنترل
نمی‌پرسد (INV-ARCH-14). پیاده‌سازی محصول را `core` با `ModuleSpec.provides["tenant_router"]` می‌بندد.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from hesabketab.kernel.context import TenantRef
from hesabketab.kernel.ports import Port, declare_port

__all__ = [
    "ReportsRouting",
    "RoutingHealth",
    "TenantRouter",
    "normalize_host",
    "slug_of",
    "tenant_router",
]

_SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,62}")
_PORT_RE = re.compile(r":\d{1,5}\Z")


class TenantRouter(Protocol):
    async def by_host(self, host: str) -> TenantRef | None:
        """`host` نرمال‌شده است (`normalize_host`). None یعنی میزبان ناشناخته: ۴۰۴ و محدودیت نرخ `unknown_host`."""
        ...


@dataclass(frozen=True, slots=True)
class RoutingHealth:
    """`stale`: نما کهنه است ولی سرویس ادامه دارد (قطعی صفحهٔ کنترل نباید سلول را از مدار بیرون ببرد)."""

    state: Literal["ok", "stale", "missing"]
    version: int | None


@runtime_checkable
class ReportsRouting(Protocol):
    """مسیریابی که نمای نسخه‌دار دارد؛ آمادگی فرایند آن را گزارش می‌کند."""

    def routing_health(self) -> RoutingHealth: ...


def normalize_host(value: str) -> str:
    """سرآیند `Host` بی پورت، بی نقطهٔ پایانی و با حرف کوچک."""
    return _PORT_RE.sub("", value.strip()).removesuffix(".").lower()


def slug_of(host: str, app_domain: str) -> str | None:
    """slug مستأجر در `{slug}.{app_domain}`؛ برچسب تودرتو یا بدشکل مستأجر نیست."""
    label = host.removesuffix(f".{app_domain}")
    return label if label != host and _SLUG_RE.fullmatch(label) else None


tenant_router: Port[TenantRouter] = declare_port("tenant_router")
