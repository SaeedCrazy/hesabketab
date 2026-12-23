"""تکرار خودکار برخورد هم‌زمان (۰۱ §۵-۵): کل handler با UnitOfWork تازه، حداکثر سه بار.

فقط برای کاری که `retry_safe` است: هیچ اثر بیرونی ندارد، چون هر اثر بیرونی از outbox یا کار پس‌زمینه می‌رود.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable, Callable
from contextvars import ContextVar

import structlog

from hesabketab.kernel.http.db_errors import RETRYABLE_SQLSTATES, database_error

__all__ = ["MAX_ATTEMPTS", "is_retryable", "run_with_retry", "will_be_retried"]

MAX_ATTEMPTS = 3
_JITTER_MIN_MS = 20
_JITTER_MAX_MS = 200
log = structlog.get_logger("hesabketab.db")
_attempts_left: ContextVar[bool] = ContextVar("hk_attempts_left", default=False)


def is_retryable(exc: BaseException) -> bool:
    """آیا علت استثنا (خودش یا زنجیرهٔ `from`) شکست سریالی (40001) یا بن‌بست (40P01) است؟"""
    current: BaseException | None = exc
    while current is not None:
        error = database_error(current)
        if error is not None:
            return error.sqlstate in RETRYABLE_SQLSTATES
        current = current.__cause__
    return False


def will_be_retried(exc: BaseException) -> bool:
    """آیا `run_with_retry` همین کار را دوباره اجرا می‌کند؟ ردیف ممیزی رد و شکست فقط برای تلاش آخر نوشته می‌شود."""
    return _attempts_left.get() and is_retryable(exc)


async def run_with_retry[T](
    attempt: Callable[[], Awaitable[T]],
    *,
    retry_safe: bool,
    sleep: Callable[[float], Awaitable[object]] = asyncio.sleep,
) -> T:
    """`attempt` باید UnitOfWork را خودش باز کند تا هر بار تراکنش تازه باشد."""
    number = 1
    while True:
        token = _attempts_left.set(retry_safe and number < MAX_ATTEMPTS)
        try:
            return await attempt()
        except Exception as exc:
            if not will_be_retried(exc):
                raise
            log.info("transaction_retried", attempt=number)
        finally:
            _attempts_left.reset(token)
        await sleep((_JITTER_MIN_MS + secrets.randbelow(_JITTER_MAX_MS - _JITTER_MIN_MS + 1)) / 1000)
        number += 1
