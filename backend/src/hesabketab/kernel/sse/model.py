"""پیام‌ها و موضوع‌های اعلان بی‌درنگ (۰۱ D-33، §۵-۱۰)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import NamedTuple, Self, override
from uuid import UUID

from hesabketab.kernel.canonical import canonical_json

__all__ = ["TOPICS", "EventId", "SseEvent", "SseMessage", "SseTopic", "register_topic"]

_TOPIC_RE = re.compile(r"[a-z][a-z_]*(\.[a-z][a-z_]*)*")
_ID_RE = re.compile(r"(\d{1,15})-(\d{1,15})")


@dataclass(frozen=True, slots=True)
class SseTopic:
    """`permission=None` یعنی هر عضو واردشدهٔ مستأجر."""

    name: str
    permission: str | None


TOPICS: dict[str, SseTopic] = {}


def register_topic(topic: SseTopic) -> SseTopic:
    """ماژول صاحب موضوع آن را هنگام بار شدن شناسنامه‌اش (`_spec`) ثبت می‌کند."""
    if not _TOPIC_RE.fullmatch(topic.name):
        raise ValueError(f"invalid SSE topic {topic.name!r}")
    if TOPICS.setdefault(topic.name, topic) != topic:
        raise ValueError(f"SSE topic {topic.name!r} is registered twice")
    return topic


@dataclass(frozen=True, slots=True)
class SseEvent:
    """«این منبع عوض شد»؛ داده هرگز در پیام نیست و کلاینت آن را با مجوز خودش از API می‌خواند."""

    key: str
    version: int | None = None
    user_id: UUID | None = None  # فقط همین کاربر؛ None = همهٔ دارندگان مجوز موضوع


class EventId(NamedTuple):
    """`<میلی‌ثانیهٔ یونیکس>-<شماره>`؛ همان شکل شناسهٔ Valkey Stream و مرتب."""

    ms: int
    seq: int

    @classmethod
    def parse(cls, value: str) -> Self | None:
        match = _ID_RE.fullmatch(value)
        return cls(int(match[1]), int(match[2])) if match else None

    @override
    def __str__(self) -> str:
        return f"{self.ms}-{self.seq}"


@dataclass(frozen=True, slots=True)
class SseMessage:
    id: EventId
    tenant_id: UUID
    topic: str
    event: SseEvent

    def encode(self) -> bytes:
        data = canonical_json({"topic": self.topic, "key": self.event.key, "version": self.event.version})
        return f"id: {self.id}\ndata: {data}\n\n".encode()
