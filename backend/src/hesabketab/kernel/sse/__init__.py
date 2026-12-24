"""رویداد بی‌درنگ با SSE (۰۱ D-33، §۵-۱۰؛ `GET /api/v1/events/stream`؛ ADR 0011).

پیام فقط می‌گوید کدام منبع عوض شد؛ کلاینت خود داده را با مجوز خودش از API می‌خواند. اعلان بهترین‌تلاش است.
"""

from __future__ import annotations

from hesabketab.kernel.sse.broker import LocalBroker, ValkeyBroker
from hesabketab.kernel.sse.hub import SseHub, SseResponse, configure_sse_hub, current_sse_hub
from hesabketab.kernel.sse.model import TOPICS, SseEvent, SseTopic, register_topic
from hesabketab.kernel.sse.runtime import serving_hub, sse_hub_of, sse_lifespan

__all__ = [
    "TOPICS",
    "LocalBroker",
    "SseEvent",
    "SseHub",
    "SseResponse",
    "SseTopic",
    "ValkeyBroker",
    "configure_sse_hub",
    "current_sse_hub",
    "register_topic",
    "serving_hub",
    "sse_hub_of",
    "sse_lifespan",
]
