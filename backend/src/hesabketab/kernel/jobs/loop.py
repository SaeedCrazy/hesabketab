"""حلقهٔ مشترک کارگر، رله و زمان‌بند: کار تا وقتی هست، سپس انتظار تا اعلان یا موعد."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import psycopg
import structlog
from sqlalchemy.exc import SQLAlchemyError

from hesabketab.kernel.http.errors import ProblemError

__all__ = ["DATABASE_TROUBLE", "POLL_S", "is_cancelled", "poll", "wait"]

POLL_S = 2.0
_MAX_PAUSE_S = 15.0
DATABASE_TROUBLE = (SQLAlchemyError, psycopg.Error, OSError, ProblemError)
log = structlog.get_logger("hesabketab.jobs")


def is_cancelled() -> bool:
    """آیا کسی خود همین task را لغو کرده است؟

    `CancelledError` بی این، از درون handler آمده (task کمکی لغوشده) و مثل هر استثنای دیگر شکست همان کار است.
    """
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


async def wait(event: asyncio.Event, seconds: float) -> None:
    try:
        async with asyncio.timeout(seconds):
            await event.wait()
    except TimeoutError:
        pass


async def poll(
    name: str,
    step: Callable[[], Awaitable[bool]],
    *,
    stop: asyncio.Event,
    event: asyncio.Event | None = None,
    every: Callable[[], float] = lambda: POLL_S,
) -> None:
    """`step` اگر True بدهد بی‌درنگ دوباره اجرا می‌شود. قطعی پایگاه داده حلقه را نمی‌کشد؛ فقط فاصله را بیشتر می‌کند.

    `event` انتظار را زودتر از `every` تمام می‌کند (اعلان، جای خالی)؛ بی آن فقط `stop` چنین می‌کند.
    """
    failures = 0
    while not stop.is_set():
        if event is not None:
            event.clear()  # پیش از نگاه کردن، تا اعلانی که وسط نگاه می‌رسد گم نشود
        try:
            busy = await step()
            failures = 0
        except DATABASE_TROUBLE as exc:
            failures += 1
            log.warning("poll_failed", loop=name, error=type(exc).__name__, failures=failures, exc_info=failures == 1)
            await wait(stop, min(every() * 2 ** min(failures, 5), _MAX_PAUSE_S))
            continue
        if not busy and not stop.is_set():
            await wait(stop if event is None else event, every())
