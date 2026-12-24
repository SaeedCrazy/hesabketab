"""حلقهٔ کارگر بی پایگاه داده: سقف هم‌زمانی، lease از دست رفته و خاموشی آرام (INV-JOB-03)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import timedelta
from typing import Any, override
from uuid import uuid4

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs
from tests.support.runtime import Note, spec
from tests.support.runtime_fakes import FakeJobStore, FakeTenants, FakeUows, claimed, soon

from hesabketab.kernel.db.uow import UnitOfWork
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.jobs import JobContext, JobRegistry, QueueName, Retryable
from hesabketab.kernel.jobs import loop as loop_module
from hesabketab.kernel.jobs import wake as wake_module
from hesabketab.kernel.jobs import worker as worker_module
from hesabketab.kernel.jobs.loop import poll
from hesabketab.kernel.jobs.runner import JobRunner, Outcome
from hesabketab.kernel.jobs.store import LEASE, ClaimedJob
from hesabketab.kernel.jobs.wake import Wake, listen
from hesabketab.kernel.jobs.worker import Worker, run_worker_once

DOWN = OperationalError("SELECT 1", {}, Exception("connection refused"))


class Gate:
    """handlerی که تا باز شدن در می‌ماند و بیشترین هم‌زمانی را می‌شمارد."""

    def __init__(self) -> None:
        self.open = asyncio.Event()
        self.running = self.peak = self.done = self.cancelled = 0

    async def __call__(self, uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        self.running += 1
        self.peak = max(self.peak, self.running)
        try:
            await self.open.wait()
            self.done += 1
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        finally:
            self.running -= 1


class Outside:
    """تماس بیرونی که تا باز شدن در می‌ماند؛ `peak` بیشترین تماس هم‌زمان است."""

    def __init__(self) -> None:
        self.gate = Gate()
        self.finished: list[int] = []

    async def prepare(self, uow: UnitOfWork, payload: Note, job: JobContext) -> str:
        return "request"

    async def call(self, prepared: str, job: JobContext) -> int:
        await self.gate(None, None, job)  # type: ignore[arg-type]
        return job.attempt

    async def finish(self, uow: UnitOfWork, payload: Note, prepared: str, result: int, job: JobContext) -> None:
        self.finished.append(result)


def runner_of(store: FakeJobStore, handler: Any, **options: Any) -> JobRunner:
    registry = JobRegistry([spec(handler)])
    return JobRunner(registry, store, FakeTenants(), worker_id="w", cell_id="local", uow=FakeUows(), **options)


def again(job: ClaimedJob) -> ClaimedJob:
    """همان کار پس از درو و برداشت دوباره: توکن و شمارهٔ تلاش تازه."""
    return replace(job, lock_token=uuid4(), attempts=job.attempts + 1)


@asynccontextmanager
async def working(store: FakeJobStore, handler: Any, **options: Any) -> AsyncIterator[tuple[Worker, asyncio.Event]]:
    stop, wake = asyncio.Event(), Wake()
    runner = options.pop("runner", None) or runner_of(store, handler)
    worker = Worker(store, runner, worker_id="w", wake=wake, **options)
    task = asyncio.create_task(worker.run(stop))
    try:
        async with asyncio.timeout(30):  # هیچ آزمونی این‌جا بی‌پایان منتظر نمی‌ماند
            yield worker, stop
        stop.set()
        wake.notify()
        async with asyncio.timeout(5):
            await task
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loop_module, "POLL_S", 0.02)
    monkeypatch.setattr(worker_module, "_SETTLING_S", 0.02)


@pytest.fixture
def quick_beats(monkeypatch: pytest.MonkeyPatch) -> None:
    """تمدید هر ۵۰ میلی‌ثانیه با lease بلند: مکث ماشین شلوغ lease را تمام نمی‌کند و آزمون به ساعت وابسته نیست."""
    monkeypatch.setattr(worker_module, "_BEATS_PER_LEASE", LEASE.total_seconds() / 0.05)


# برای آزمون‌هایی که پایان خود lease را می‌سنجند؛ باید از مکث یک ماشین شلوغ بلندتر باشد
SHORT = timedelta(seconds=1.5)


async def test_never_more_than_the_concurrency() -> None:
    gate, store = Gate(), FakeJobStore(*(claimed() for _ in range(9)))
    async with working(store, gate, concurrency=3, queues=[QueueName.DEFAULT]) as (worker, _):
        await soon(lambda: gate.running == 3)
        await asyncio.sleep(0.05)
        assert (worker.in_flight, len(store.waiting)) == (3, 6)
        gate.open.set()
        await soon(lambda: gate.done == 9)
    assert gate.peak == 3
    assert store.settled == []


async def test_heavy_jobs_have_their_own_cap() -> None:
    gate = Gate()
    store = FakeJobStore(*(claimed(queue="heavy") for _ in range(4)), claimed(), claimed())
    async with working(store, gate, concurrency=5, heavy_cap=1):
        await soon(lambda: gate.running == 3)
        await asyncio.sleep(0.05)
        assert [job.queue for job in store.waiting] == ["heavy"] * 3
        gate.open.set()
        await soon(lambda: gate.done == 6)


async def test_a_worker_of_one_queue_asks_only_for_that_queue() -> None:
    store = FakeJobStore(claimed(queue="report"))
    async with working(store, Gate(), queues=[QueueName.HEAVY, QueueName.HEAVY]):
        await soon(lambda: len(store.claims) > 2)
    assert {queues for queues, _ in store.claims} == {(QueueName.HEAVY,)}
    assert len(store.waiting) == 1


@pytest.mark.inv("INV-JOB-03")
@pytest.mark.usefixtures("quick_beats")
async def test_a_job_whose_lease_is_lost_is_cancelled_and_not_released() -> None:
    gate, job, other = Gate(), claimed(), claimed()
    store = FakeJobStore(job, other)
    async with working(store, gate) as (worker, _):
        await soon(lambda: gate.running == 2)
        store.lost.add(job.id)
        with capture_logs() as logs:
            await soon(lambda: gate.cancelled == 1)
            await soon(lambda: worker.in_flight == 1)
        assert "job_cancelled_after_lost_lease" in {entry["event"] for entry in logs}
        gate.open.set()
        await soon(lambda: gate.done == 1)
    assert store.settled == []  # کارگر دیگری صاحب آن است؛ به صف برگرداندنش کار او را خراب می‌کرد


@pytest.mark.usefixtures("quick_beats")
async def test_a_failed_heartbeat_is_not_a_lost_lease() -> None:
    gate, store = Gate(), FakeJobStore(claimed())
    async with working(store, gate):
        await soon(lambda: gate.running == 1)
        store.trouble = [DOWN]
        beats = store.beats
        await soon(lambda: store.beats > beats + 3)
        assert (gate.running, gate.cancelled) == (1, 0)
        gate.open.set()


@pytest.mark.inv("INV-JOB-03")
async def test_a_lease_that_could_not_be_renewed_ends_the_run() -> None:
    """پایگاه داده بیش از یک lease در دسترس نبود: درو کار را به کارگر دیگری داده است، پس تماس بیرونی این‌جا نمی‌ماند."""
    outside, store = Outside(), FakeJobStore(claimed(), lease=SHORT)
    with capture_logs() as logs:
        async with working(store, outside) as (worker, _):
            await soon(lambda: outside.gate.running == 1)
            store.trouble = [DOWN] * 1000
            await soon(lambda: outside.gate.cancelled == 1)
            await soon(lambda: worker.in_flight == 0)
            store.trouble = []
    assert "job_cancelled_after_lost_lease" in {entry["event"] for entry in logs}
    assert store.settled == []


@pytest.mark.inv("INV-JOB-03")
async def test_a_heartbeat_without_an_answer_does_not_hide_the_end_of_the_lease() -> None:
    class Silent(FakeJobStore):
        @override
        async def heartbeat(self, held: Any) -> Any:
            self.beats += 1
            await asyncio.Event().wait()

    outside, store = Outside(), Silent(claimed(), lease=SHORT)
    async with working(store, outside):
        await soon(lambda: outside.gate.cancelled == 1)
    assert store.beats >= 2


@pytest.mark.inv("INV-JOB-03")
async def test_the_same_worker_never_makes_the_same_call_twice_at_once() -> None:
    """همین کارگر کاری را که هنوز در دست دارد دوباره برمی‌دارد: اجرای پیشین تمام می‌شود، بعد تازه آغاز می‌شود."""
    outside, job = Outside(), claimed()
    store = FakeJobStore(job)
    async with working(store, outside) as (worker, _):
        await soon(lambda: outside.gate.running == 1)
        store.waiting.append(again(job))
        await soon(lambda: outside.gate.cancelled == 1)
        await soon(lambda: outside.gate.running == 1)
        assert worker.in_flight == 1
        outside.gate.open.set()
    assert (outside.gate.peak, outside.finished) == (1, [2])


@pytest.mark.inv("INV-JOB-03")
@pytest.mark.usefixtures("quick_beats")
async def test_a_job_taken_again_during_a_slow_report_keeps_its_lease() -> None:
    """شکست با «همین حالا دوباره» و گزارشی که هنوز می‌رود: برداشت دوم پرواز خودش را دارد و پایان اولی گمش نمی‌کند."""
    outside, reporting, job = Outside(), asyncio.Event(), claimed()

    class First(Outside):
        @override
        async def call(self, prepared: str, job: JobContext) -> int:
            if job.attempt == 1:
                raise Retryable("rate_limited", after=timedelta(0))
            return await outside.call(prepared, job)

    async def report(done: ClaimedJob, outcome: Outcome | None) -> None:
        if outcome is Outcome.RETRY:
            store.waiting.append(again(job))
            reporting.set()
            await asyncio.sleep(0.05)

    store = FakeJobStore(job)
    async with working(store, None, runner=runner_of(store, First(), report=report)) as (worker, stop):
        await reporting.wait()
        await soon(lambda: outside.gate.running == 1)
        await soon(lambda: worker.in_flight == 1)
        beats = store.beats
        await soon(lambda: store.beats > beats + 1)
        assert store.held == {store.taken[-1].lock_token}  # heartbeat همان برداشت تازه را تمدید می‌کند
        worker._grace = timedelta(0)
        stop.set()
    assert [(s.status, s.error["code"]) for s in store.settled] == [
        ("queued", "rate_limited"),
        ("queued", "core.job.interrupted"),  # خاموشی هم آن را می‌شناسد
    ]


@pytest.mark.parametrize("concurrency", [1, 4])
async def test_heavy_jobs_are_not_starved_by_a_full_light_queue(concurrency: int) -> None:
    """صف سبک هرگز خالی نمی‌شود؛ کار سنگین سررسیده باید پس از شمار محدودی کار سبک آغاز شود."""
    order: list[str] = []

    class Endless(FakeJobStore):
        @override
        async def claim(self, queues: Any, *, worker: str, limit: int) -> list[ClaimedJob]:
            self.waiting += [claimed() for _ in range(limit)]
            taken = await super().claim(queues, worker=worker, limit=limit)
            order.extend(job.queue for job in taken)
            return taken

    async def quick_job(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        await asyncio.sleep(0.001)

    store = Endless(claimed(queue="heavy"))
    async with working(store, quick_job, concurrency=concurrency):
        await soon(lambda: "heavy" in order)
    assert order.index("heavy") <= 2 * concurrency


async def test_heavy_jobs_leave_one_place_for_light_ones() -> None:
    gate, store = Gate(), FakeJobStore(*(claimed(queue="heavy") for _ in range(6)))
    async with working(store, gate, concurrency=3, heavy_cap=4):
        await soon(lambda: gate.running == 2)
        store.waiting.append(claimed())
        await soon(lambda: gate.running == 3)
        assert {job.queue for job in store.waiting} == {"heavy"}
        gate.open.set()
        await soon(lambda: gate.done == 7)


async def test_beating_with_nothing_in_hand_asks_nothing() -> None:
    store = FakeJobStore()
    await Worker(store, runner_of(store, Gate()), worker_id="w").beat()
    assert store.beats == 0


async def test_shutdown_lets_running_jobs_finish() -> None:
    gate, store = Gate(), FakeJobStore(claimed())
    async with working(store, gate) as (_, stop):
        await soon(lambda: gate.running == 1)
        stop.set()
        store.waiting.append(claimed())  # پس از خاموشی چیزی برداشته نمی‌شود
        asyncio.get_running_loop().call_later(0.05, gate.open.set)
    assert (gate.done, gate.cancelled, len(store.waiting), store.settled) == (1, 0, 1, [])


async def test_jobs_past_the_grace_go_back_to_the_queue_without_an_attempt() -> None:
    gate, store = Gate(), FakeJobStore(claimed(), claimed())
    async with working(store, gate, grace=timedelta(milliseconds=30)) as (_, stop):
        await soon(lambda: gate.running == 2)
        stop.set()
    assert gate.cancelled == 2
    assert [(s.status, s.refund, s.error["code"]) for s in store.settled] == [
        ("queued", True, "core.job.interrupted")
    ] * 2


async def test_a_release_that_fails_is_left_to_the_reaper() -> None:
    gate, store = Gate(), FakeJobStore(claimed())
    with capture_logs() as logs:
        async with working(store, gate, grace=timedelta(0)) as (_, stop):
            await soon(lambda: gate.running == 1)
            store.trouble = [DOWN, DOWN, DOWN]
            stop.set()
    assert "job_release_failed" in {entry["event"] for entry in logs}


async def test_a_settlement_that_fails_does_not_stop_the_worker() -> None:
    calls: list[int] = []

    async def broken(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        calls.append(1)
        if len(calls) == 1:
            store.trouble = [DOWN]
            raise ValueError

    store = FakeJobStore(claimed())
    with capture_logs() as logs:
        async with working(store, broken) as (worker, _):
            await soon(lambda: calls and not worker.in_flight)
            store.waiting.append(claimed())
            await soon(lambda: len(store.results) == 1)
    assert "job_settlement_failed" in {entry["event"] for entry in logs}


async def test_one_turn_runs_in_order() -> None:
    order: list[Any] = []

    class Recorder(FakeJobStore):
        @override
        async def lock(self, uow: UnitOfWork, job: ClaimedJob) -> bool:
            order.append(job.id)
            return True

    async def note(uow: UnitOfWork, payload: Note, job: JobContext) -> None:
        return None

    store = Recorder(*(claimed() for _ in range(5)))
    expected = [job.id for job in store.waiting][:4]
    runs = await run_worker_once(store, runner_of(store, note), worker_id="w", limit=4)
    assert ([r.job.id for r in runs], order) == (expected, expected)
    assert {r.outcome for r in runs} == {Outcome.SUCCEEDED}


# ---------------------------------------------------------------- حلقه و بیداری


async def run_poll(step: Callable[[], Awaitable[bool]], stop: asyncio.Event, **options: Any) -> None:
    async with asyncio.timeout(3):
        await poll("test", step, stop=stop, **options)


async def test_the_loop_survives_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    stop, turns = asyncio.Event(), 0
    pauses: list[float] = []

    async def pause(event: asyncio.Event, seconds: float) -> None:
        pauses.append(seconds)

    monkeypatch.setattr(loop_module, "wait", pause)

    async def step() -> bool:
        nonlocal turns
        turns += 1
        if turns <= 7:
            raise (DOWN, OSError(), ProblemError(ErrorCode.SERVICE_UNAVAILABLE))[turns % 3]
        stop.set()
        return False

    await run_poll(step, stop, every=lambda: 1.0)
    assert pauses == [2, 4, 8, 15, 15, 15, 15]  # هر بار بیشتر، تا سقف


async def test_a_bug_in_the_loop_is_not_swallowed() -> None:
    async def step() -> bool:
        raise KeyError("bug")

    with pytest.raises(KeyError):
        await run_poll(step, asyncio.Event())


async def test_a_notification_during_the_look_is_not_lost() -> None:
    stop, wake, turns = asyncio.Event(), Wake(), 0
    event = wake.event()

    async def step() -> bool:
        nonlocal turns
        turns += 1
        if turns == 1:
            wake.notify()  # وسط نگاه کردن رسید
        else:
            stop.set()
        return False

    await run_poll(step, stop, event=event, every=lambda: 60.0)
    assert turns == 2


async def test_every_loop_has_its_own_wake_up() -> None:
    wake = Wake()
    first, second = wake.event(), wake.event()
    wake.notify()
    first.clear()
    assert second.is_set()


async def test_the_listener_keeps_trying(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wake_module, "_RECONNECT_MIN_S", 0.01)
    stop = asyncio.Event()
    with capture_logs() as logs:
        task = asyncio.create_task(listen("postgresql://x@127.0.0.1:1/x", Wake(), cell_id="local", stop=stop))
        await soon(lambda: len(logs) >= 3)
        stop.set()
        async with asyncio.timeout(3):
            await task
    assert [entry["retry_in_s"] for entry in logs[:3]] == [0.01, 0.02, 0.04]
