"""رویداد دامنه پس از ثبت: رله‌گر و مشترکان (۰۱ D-06، §۴-۲، §۵-۷؛ ADR 0011).

نوشتن رویداد کار `UnitOfWork.record_event` است: رویداد و ردیف‌های تحویلش در همان تراکنش فرمان ثبت می‌شوند. این بسته
تحویل‌ها را به handler ماژول‌ها می‌رساند.
"""

from __future__ import annotations

from hesabketab.kernel.events.relay import DeliveryRun, Relay, run_relay_once
from hesabketab.kernel.events.store import ClaimedDelivery, DeliveryStore
from hesabketab.kernel.events.subscribers import EventHandler, EventSubscriber, NoHandlerError, SubscriberRegistry

__all__ = [
    "ClaimedDelivery",
    "DeliveryRun",
    "DeliveryStore",
    "EventHandler",
    "EventSubscriber",
    "NoHandlerError",
    "Relay",
    "SubscriberRegistry",
    "run_relay_once",
]
