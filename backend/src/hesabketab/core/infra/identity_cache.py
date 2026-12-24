"""کش گواهی‌های درست در حافظهٔ همین فرایند (۰۲ §۵.۲: LRU با TTL ۳۰ ثانیه).

۳۰ ثانیه سقف زمانی است که فرایند دیگری ابطال، تعلیق یا چرخش را نمی‌بیند؛ همین فرایند همان لحظه می‌بیند. گواهی نادرست
نگه داشته نمی‌شود و خود توکن هم در کلید نیست، فقط hash آن.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from ipaddress import IPv4Network, IPv6Network
from uuid import UUID

from hesabketab.kernel.http.credentials import RequestContextSeed

__all__ = ["CACHE_TTL_S", "CREDENTIALS", "CredentialCache"]

CACHE_TTL_S = 30.0
_MAX_ENTRIES = 10_000


@dataclass(frozen=True, slots=True)
class _Entry:
    seed: RequestContextSeed
    deadline: float
    networks: tuple[IPv4Network | IPv6Network, ...]


class CredentialCache:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._entries: OrderedDict[bytes, _Entry] = OrderedDict()
        self.generation = 0

    def get(self, key: bytes) -> _Entry | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        if entry.deadline <= self._clock():
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return entry

    def put(
        self,
        key: bytes,
        seed: RequestContextSeed,
        *,
        valid_for_s: float,
        generation: int,
        networks: tuple[IPv4Network | IPv6Network, ...] = (),
    ) -> None:
        """`generation` پیش از خواندن پایگاه داده برداشته شده است: اگر در این میان چیزی باطل شده، پاسخ خوانده‌شده شاید
        پیش از آن باشد و نگه داشته نمی‌شود."""
        if generation != self.generation or valid_for_s <= 0:
            return
        self._entries[key] = _Entry(seed, self._clock() + min(valid_for_s, CACHE_TTL_S), networks)
        self._entries.move_to_end(key)
        if len(self._entries) > _MAX_ENTRIES:
            self._entries.popitem(last=False)

    def drop(self, *owners: UUID) -> None:
        """همهٔ گواهی‌هایی که کاربر، نشست، دستگاه یا کلید API آن‌ها یکی از `owners` است."""
        self.generation += 1
        gone = set(owners)
        for key in [key for key, entry in self._entries.items() if gone & _owners(entry.seed)]:
            del self._entries[key]

    def clear(self) -> None:
        self.generation += 1
        self._entries.clear()


def _owners(seed: RequestContextSeed) -> set[UUID | None]:
    principal = seed.principal
    return {principal.user_id, principal.device_id, principal.api_key_id, seed.session_id}


CREDENTIALS = CredentialCache()
