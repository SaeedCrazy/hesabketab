"""ساخت سندهای کانال کنترل از سند پیشین و یک تغییر (۰۹ D-P07، §۵-۶). خالص و بی I/O؛ امضا و نگهداری کار لایه‌های دیگر است.

نسخه همیشه «پیشین به‌علاوهٔ یک» است و سند کامل است، نه تفاوت. قاعده‌هایی که سلول هم می‌سنجد این‌جا زودتر رد می‌شوند تا سند
امضاشده‌ای بیرون نرود که هیچ سلولی نمی‌پذیرد. چون سند کامل است، سندی که روی یک سند زمان‌دار ساخته شود تغییر آن را هم در خود
دارد؛ پس پیش از زمان آن بی‌اثر می‌ماند یا ساخته نمی‌شود.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from hesabketab.contracts.control.v1 import (
    EntitlementView,
    PlacementView,
    RouteEntry,
    RoutingSnapshot,
    SubscriptionBanner,
    SupportPolicy,
    TenantDesiredState,
    TenantRunState,
)
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = [
    "ControlDocumentError",
    "DesiredStateBuilder",
    "RoutingSnapshotBuilder",
    "StateChange",
    "TenantIdentity",
]


class ControlDocumentError(ValueError):
    """تغییری که سند پیشین اجازه‌اش را نمی‌دهد."""


@dataclass(frozen=True, slots=True)
class TenantIdentity:
    """فقط سند نخست آن را می‌گیرد؛ نام میزبان و مستأجر پس از آن عوض نمی‌شود."""

    tenant_id: UUID
    slug: str
    placement: PlacementView


@dataclass(frozen=True, slots=True)
class StateChange:
    """آنچه در این نسخه عوض می‌شود. فیلدی که داده نشود همان مقدار پیشین می‌ماند."""

    identity: TenantIdentity | None = None
    status: TenantRunState | None = None
    status_reason: str | None = None
    entitlements: Iterable[EntitlementView] = ()  # افزوده یا جایگزین با همان `key`
    dropped: frozenset[str] = frozenset()  # کلیدهایی که دیگر در طرح نیستند
    credit: Mapping[str, int] = field(default_factory=dict)  # مجموع تازه، نه افزایش
    modules: frozenset[str] | None = None
    packs: frozenset[str] | None = None
    flags: Mapping[str, bool] = field(default_factory=dict)
    subscription: SubscriptionBanner | None = None
    support: SupportPolicy | None = None
    effective_at: datetime | None = None  # None: همین حالا


class DesiredStateBuilder:
    def __init__(self, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()

    def next(
        self, previous: TenantDesiredState | None, change: StateChange, *, issued: int | None = None
    ) -> TenantDesiredState:
        """`issued`: بالاترین نسخه‌ای که تا امروز داده شده، وقتی `previous` آن نیست؛ یعنی سند تازه جای سندهای زمان‌داری را
        می‌گیرد که هنوز اثر نکرده‌اند."""
        now = self._clock.now()
        effective_at = change.effective_at or now
        base = _first(change, now) if previous is None else previous
        if previous is not None and effective_at < previous.effective_at:
            raise ControlDocumentError(
                f"version {previous.version} takes effect at {previous.effective_at.isoformat()} and this change would"
                " bring it forward; give a later --effective-at, or --discard-scheduled to replace it"
            )
        if previous is not None and change.identity is not None:
            raise ControlDocumentError("the tenant and its host name are fixed by the first document")
        if previous is not None and previous.status == "archived":
            raise ControlDocumentError("an archived tenant has no next state")
        fresh = {e.key: e for e in change.entitlements}
        kept = [e for e in base.entitlements if e.key not in fresh and e.key not in change.dropped]
        values = {
            "version": max(issued or 0, 0 if previous is None else previous.version) + 1,
            "status": change.status or base.status,
            "status_reason": change.status_reason if change.status is not None else base.status_reason,
            "entitlements": tuple(sorted([*kept, *fresh.values()], key=lambda e: e.key)),
            "credit": _credit(base.credit, change.credit),
            "modules": base.modules if change.modules is None else change.modules,
            "packs": base.packs if change.packs is None else change.packs,
            "flags": {**base.flags, **change.flags},
            "subscription": change.subscription or base.subscription,
            "support": change.support or base.support,
            "issued_at": now,
            "effective_at": effective_at,
        }
        return TenantDesiredState.model_validate(dict(base) | values)


def _first(change: StateChange, now: datetime) -> TenantDesiredState:
    who = change.identity
    if who is None:
        raise ControlDocumentError("the first document needs the tenant, its host name and its placement")
    return TenantDesiredState(
        version=1,
        tenant_id=who.tenant_id,
        slug=who.slug,
        status="active",
        placement=who.placement,
        issued_at=now,
        effective_at=now,
    )


def _credit(old: Mapping[str, int], new: Mapping[str, int]) -> dict[str, int]:
    """اعتبار مجموع خرید تا امروز است. کم شدن آن در سلول یعنی مصرف بیش از اعتبار؛ پس‌دادن پول سند جدا دارد (فاز ۸)."""
    for key, value in new.items():
        if value < old.get(key, 0):
            raise ControlDocumentError(f"{key} is a running total and cannot go down from {old[key]} to {value}")
    return {**old, **new}


class RoutingSnapshotBuilder:
    def __init__(self, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()

    def next(self, previous: RoutingSnapshot | None, entries: Mapping[str, RouteEntry]) -> RoutingSnapshot:
        """`entries` همهٔ مستأجرهاست؛ نامی که نیاید دیگر پاسخ نمی‌گیرد."""
        owners = [e.tenant_id for e in entries.values()]
        if len(set(owners)) != len(owners):
            raise ControlDocumentError("one tenant has two host names")
        return RoutingSnapshot(
            version=1 if previous is None else previous.version + 1,
            generated_at=self._clock.now(),
            entries=dict(entries),
        )
