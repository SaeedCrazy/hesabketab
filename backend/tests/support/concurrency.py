"""`race(n, fn)`: n اجرای هم‌زمان با اتصال‌های واقعی."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable


async def race[T](n: int, fn: Callable[[int], Awaitable[T]]) -> list[T | Exception]:
    """`fn(0) … fn(n-1)` هرکدام در task خودش و با هم آغاز می‌شوند. استثناها در نتیجه می‌آیند، به ترتیب شماره.

    هر `fn` باید `unit_of_work` خودش را باز کند؛ پس n تراکنش و n اتصال هم‌زمان داریم.
    """
    barrier = asyncio.Barrier(n)

    async def run(index: int) -> T:
        await barrier.wait()
        return await fn(index)

    results = await asyncio.gather(*(run(i) for i in range(n)), return_exceptions=True)
    outcome: list[T | Exception] = []
    for result in results:
        if isinstance(result, BaseException) and not isinstance(result, Exception):
            raise result
        outcome.append(result)
    return outcome


def failures[T](results: list[T | Exception]) -> list[Exception]:
    return [r for r in results if isinstance(r, Exception)]
