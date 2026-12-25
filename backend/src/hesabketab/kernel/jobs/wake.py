"""بیدار کردن حلقه‌ها با `NOTIFY hk_wake` (۰۱ §۵-۷، «بیدار شدن»).

اعلان فقط تأخیر را کم می‌کند. هر حلقه هر دو ثانیه هم نگاه می‌کند، پس اعلان گم‌شده (قطع اتصال، راه‌اندازی دوباره) هیچ
کاری را جا نمی‌گذارد. LISTEN روی اتصال مستقیم PostgreSQL است: PgBouncer در حالت تراکنشی اعلان را نمی‌رساند.
"""

from __future__ import annotations

import asyncio
from weakref import WeakSet

import psycopg
import structlog

from hesabketab.kernel.db.outbox import WAKE_CHANNEL

__all__ = ["Wake", "listen"]

_RECONNECT_MIN_S = 1.0
_RECONNECT_MAX_S = 30.0
_CHECK_S = 5.0  # هر چند ثانیه یک بار پایان فرایند سنجیده می‌شود
log = structlog.get_logger("hesabketab.jobs")


class Wake:
    """اعلان به چند حلقهٔ همین فرایند؛ هر حلقه رویداد خودش را دارد تا بیداری یکی از دیگری گرفته نشود."""

    def __init__(self) -> None:
        self._events: WeakSet[asyncio.Event] = WeakSet()

    def event(self) -> asyncio.Event:
        event = asyncio.Event()
        self._events.add(event)
        return event

    def notify(self) -> None:
        for event in self._events:
            event.set()


async def listen(dsn: str, wake: Wake, *, cell_id: str, stop: asyncio.Event) -> None:
    """تا `stop` گوش می‌دهد و پس از هر قطعی دوباره وصل می‌شود. وصل شدن خودش یک بیداری است: شاید اعلانی گم شده باشد."""
    pause = _RECONNECT_MIN_S
    while not stop.is_set():
        try:
            async with await psycopg.AsyncConnection.connect(dsn, autocommit=True, application_name="hk-wake") as conn:
                await conn.execute(f"LISTEN {WAKE_CHANNEL}")
                wake.notify()
                pause = _RECONNECT_MIN_S
                while not stop.is_set():
                    async for message in conn.notifies(timeout=_CHECK_S):
                        if message.payload == cell_id:
                            wake.notify()
                        if stop.is_set():
                            break
        except (psycopg.Error, OSError) as exc:
            log.warning("wake_listener_lost", error=type(exc).__name__, retry_in_s=pause)
            await asyncio.sleep(pause)
            pause = min(pause * 2, _RECONNECT_MAX_S)
