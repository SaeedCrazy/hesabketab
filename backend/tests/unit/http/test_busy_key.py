"""نوبت منتظران یک کلید idempotency در `hk_route` (ADR 0012 §۳)، بی پایگاه داده.

INV-IDEM-02، INV-API-02.
"""

from __future__ import annotations

import asyncio
import gc
import time
from collections import Counter

import pytest

from hesabketab.kernel.http import route
from hesabketab.kernel.http.idempotency import BusyIdempotencyKeyError

pytestmark = pytest.mark.inv("INV-IDEM-02", "INV-API-02")

CROWD = 30


class Key:
    """کلیدی که درخواست اول در دست دارد. `asked` شمار پرسش‌ها و `most` بیشترین پرسش هم‌زمان پس از نوبت نخست است."""

    def __init__(self) -> None:
        self.held = True
        self.asked: Counter[int] = Counter()
        self.together = self.most = 0
        self.failures = 0
        self.slow: asyncio.Event | None = None

    async def ask(self, who: int) -> str:
        self.asked[who] += 1
        queued = self.asked[who] > 1
        self.together += queued
        self.most = max(self.most, self.together)
        try:
            await asyncio.sleep(0.001)
        finally:
            self.together -= queued
        if self.held:
            raise BusyIdempotencyKeyError
        if self.slow is not None:
            await self.slow.wait()
        if self.failures:
            self.failures -= 1
            raise ValueError("the handler of this waiter failed")
        return f"answer of {who}"

    def crowd(self, size: int = CROWD) -> list[asyncio.Task[str]]:
        return [
            asyncio.create_task(route._run(lambda who=who: self.ask(who), retry_safe=True, turn=self))  # type: ignore[misc]
            for who in range(size)
        ]


@pytest.fixture
def key() -> Key:
    return Key()


async def test_one_waiter_asks_and_everyone_gets_the_answer(key: Key) -> None:
    waiting = key.crowd()
    await asyncio.sleep(0.4)
    assert len(key.asked) == CROWD  # هرکس یک بار خودش پرسیده است
    assert 1 <= key.asked.total() - CROWD <= 8
    key.held = False
    assert await asyncio.gather(*waiting) == [f"answer of {who}" for who in range(CROWD)]
    assert key.most == 1


@pytest.mark.parametrize("failures", [0, CROWD], ids=["answered", "failed"])
async def test_the_rest_do_not_pause_once_the_key_is_free(
    key: Key, monkeypatch: pytest.MonkeyPatch, failures: int
) -> None:
    monkeypatch.setattr(route, "_BUSY_KEY_PAUSE_S", (0.4, 0.4))
    waiting = key.crowd()
    await asyncio.sleep(0.05)
    key.held, key.failures = False, failures
    started = time.monotonic()
    answers = await asyncio.gather(*waiting, return_exceptions=True)
    assert Counter(type(a) for a in answers) == {(ValueError if failures else str): CROWD}
    assert time.monotonic() - started < 3  # با مکث برای هر نفر دست‌کم ۶ ثانیه می‌شد


async def test_nobody_asks_again_when_the_time_is_over(key: Key, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(route, "_BUSY_KEY_WAIT_S", 0.3)
    answers = await asyncio.gather(*key.crowd(), return_exceptions=True)
    assert {type(a) for a in answers} == {BusyIdempotencyKeyError}
    assert key.asked.total() - CROWD <= 8


async def test_a_pause_longer_than_the_time_left_is_not_taken(key: Key, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(route, "_BUSY_KEY_WAIT_S", 0.3)
    monkeypatch.setattr(route, "_BUSY_KEY_PAUSE_S", (0.4, 0.4))
    answers = await asyncio.gather(*key.crowd(), return_exceptions=True)
    assert {type(a) for a in answers} == {BusyIdempotencyKeyError}
    assert key.asked.total() == CROWD


async def test_a_queued_waiter_gives_up_at_the_deadline(key: Key, monkeypatch: pytest.MonkeyPatch) -> None:
    """درخواست اول شکست خورده و نوبت‌دار کارِ کند را خودش می‌کند: بقیه پشت او بیش از مهلت خود نمی‌مانند."""
    monkeypatch.setattr(route, "_BUSY_KEY_WAIT_S", 0.5)
    waiting = key.crowd(5)
    await asyncio.sleep(0.05)
    key.slow, key.held = asyncio.Event(), False
    done, working = await asyncio.wait(waiting, timeout=3)
    assert ([type(task.exception()) for task in done], len(working)) == ([BusyIdempotencyKeyError] * 4, 1)
    key.slow.set()
    assert (await working.pop()).startswith("answer of")


async def test_a_waiter_that_fails_or_leaves_hands_the_turn_on(key: Key) -> None:
    waiting = key.crowd(5)
    await asyncio.sleep(0.1)
    asking = max(key.asked, key=lambda who: key.asked[who])
    waiting[asking].cancel()  # کلاینتی که نوبت دارد می‌رود
    key.failures, key.held = 1, False
    answers = await asyncio.gather(*waiting, return_exceptions=True)
    kinds = Counter(type(a) for a in answers)
    assert kinds == {asyncio.CancelledError: 1, ValueError: 1, str: 3}


async def test_waiters_of_another_key_have_their_own_turn(key: Key) -> None:
    other = Key()
    first, second = key.crowd(3), other.crowd(3)
    await asyncio.sleep(0.1)
    other.held = False
    assert len(await asyncio.gather(*second)) == 3
    assert not any(task.done() for task in first)
    key.held = False
    assert len(await asyncio.gather(*first)) == 3


async def test_a_turn_nobody_waits_for_is_forgotten(key: Key) -> None:
    waiting = key.crowd(3)
    await asyncio.sleep(0.05)
    assert key in route._turns
    key.held = False
    await asyncio.gather(*waiting)
    del waiting
    gc.collect()
    assert key not in route._turns
