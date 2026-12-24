"""مشترکان رویداد این فرایند، از `ModuleSpec.event_subscriptions` (۰۱ §۵-۷، ۰۲ §۵.۱۲).

کدام رویداد به کدام مشترک می‌رسد کار پایگاه داده است (`core.event_subscription` و تریگر `outbox_fanout`)؛ این‌جا فقط
handler هر تحویل پیدا می‌شود.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any, Protocol, runtime_checkable

from hesabketab.contracts.events import EventEnvelope
from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.modules import ModuleSpec

__all__ = ["EventHandler", "EventSubscriber", "NoHandlerError", "SubscriberRegistry"]

type EventHandler = Callable[[UnitOfWork, EventEnvelope], Awaitable[None]]


@runtime_checkable
class EventSubscriber(Protocol):
    """اثرش در همان تراکنش `done` ثبت می‌شود؛ پس هر رویداد برای هر مشترک دقیقاً یک بار اثر پایگاه داده‌ای دارد."""

    async def handle(self, uow: UnitOfWork, event: EventEnvelope) -> None: ...


class NoHandlerError(LookupError):
    """این نسخه handler این رویداد را ندارد (نسخهٔ تازه‌تری مشترک را گسترش داده است)."""


class SubscriberRegistry:
    def __init__(self, handlers: Mapping[str, Mapping[str, EventHandler]]) -> None:
        self._handlers = {name: dict(patterns) for name, patterns in handlers.items()}

    @classmethod
    def from_modules(cls, modules: Iterable[ModuleSpec], resolve: Callable[[str], Any]) -> SubscriberRegistry:
        handlers: dict[str, dict[str, EventHandler]] = {}
        for module in modules:
            for subscription in module.event_subscriptions:
                target = resolve(subscription.handler)
                handler: EventHandler = target.handle if isinstance(target, EventSubscriber) else target
                patterns = handlers.setdefault(subscription.subscriber, {})
                if taken := patterns.keys() & subscription.event_types:
                    raise ValueError(f"{subscription.subscriber}: {sorted(taken)} has two handlers")
                patterns |= dict.fromkeys(subscription.event_types, handler)
        return cls(handlers)

    @property
    def names(self) -> tuple[str, ...]:
        """فقط تحویل‌های همین مشترکان برداشته می‌شوند؛ بقیه برای فرایندی که handlerشان را دارد می‌مانند."""
        return tuple(sorted(self._handlers))

    def handler(self, subscriber: str, event_type: str) -> EventHandler:
        """نام دقیق، سپس بلندترین الگوی `<module>.<aggregate>.*` و سرانجام `*`."""
        patterns = self._handlers.get(subscriber, {})
        if event_type in patterns:
            return patterns[event_type]
        wide = [p for p in patterns if p.endswith("*") and event_type.startswith(p[:-1])]
        if not wide:
            raise NoHandlerError(f"{subscriber} has no handler for {event_type}")
        return patterns[max(wide, key=len)]
