"""فرایند کارگر: برداشتن، نگه داشتن lease، اجرا و خاموشی آرام (۰۱ §۵-۶)."""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from uuid import UUID

import structlog

from hesabketab.kernel.jobs.loop import DATABASE_TROUBLE, poll
from hesabketab.kernel.jobs.runner import JobRunner, Outcome
from hesabketab.kernel.jobs.spec import QueueName
from hesabketab.kernel.jobs.store import ClaimedJob, JobStore
from hesabketab.kernel.jobs.wake import Wake

__all__ = ["HEAVY_CAP", "JobRun", "Worker", "run_worker_once"]

HEAVY_CAP = 4  # کار سنگین هم‌زمان در هر کارگر؛ سقف هر مستأجر در پایگاه داده است
GRACE = timedelta(seconds=20)
_BEATS_PER_LEASE = 3  # دو تمدید ناموفق پشت سر هم هنوز lease را از دست نمی‌دهد
_RELEASE_S = 5.0
_SETTLING_S = 1.0
log = structlog.get_logger("hesabketab.jobs")


@dataclass(frozen=True, slots=True)
class JobRun:
    job: ClaimedJob
    outcome: Outcome


@dataclass(slots=True, eq=False)
class _Flight:
    """یک برداشت در حال اجرا. `expiry` پایان lease از دید همین کارگر است و با هر تمدید موفق جلو می‌رود."""

    job: ClaimedJob
    lost: bool = False
    task: asyncio.Task[None] = field(init=False)
    expiry: asyncio.TimerHandle | None = None


class Worker:
    def __init__(
        self,
        store: JobStore,
        runner: JobRunner,
        *,
        worker_id: str,
        queues: Collection[QueueName] = tuple(QueueName),
        concurrency: int = 10,
        heavy_cap: int = HEAVY_CAP,
        grace: timedelta = GRACE,
        wake: Wake | None = None,
    ) -> None:
        self._store = store
        self._runner = runner
        self._worker_id = worker_id
        self._light = tuple(q for q in dict.fromkeys(queues) if q is not QueueName.HEAVY)
        self._concurrency = concurrency
        # کارگری که کار سبک هم دارد یک جا برایش نگه می‌دارد
        room = max(1, concurrency - 1) if self._light else concurrency
        self._heavy_cap = min(heavy_cap, room) if QueueName.HEAVY in queues else 0
        self._heavy_first = False
        self._grace = grace
        self._event = (wake or Wake()).event()
        self._flights: dict[UUID, _Flight] = {}  # با توکن قفل: یک کار می‌تواند دو برداشت داشته باشد

    @property
    def in_flight(self) -> int:
        return len(self._flights)

    async def run(self, stop: asyncio.Event) -> None:
        """تا `stop`. سپس چیزی برنمی‌دارد، به کارهای در جریان `grace` مهلت می‌دهد و مانده‌ها را به صف برمی‌گرداند."""
        heartbeat = asyncio.create_task(self._heartbeat())
        try:
            await poll("worker", self._fill, event=self._event, stop=stop)
            await self._land()
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    # ---------------------------------------------------------------- برداشتن

    async def _fill(self) -> bool:
        """جاهای خالی را پر می‌کند. True یعنی شاید باز هم کار مانده باشد.

        نوبت نخست میان کار سنگین و سبک یکی در میان است؛ وگرنه جایی که با صف پر کار سبک خالی می‌شود هرگز به کار سنگین
        نمی‌رسد.
        """
        self._heavy_first = not self._heavy_first
        turns = (self._claim_heavy, self._claim_light)
        claimed = 0
        for turn in turns if self._heavy_first else reversed(turns):
            claimed += await turn()
        return claimed > 0

    async def _claim_light(self) -> int:
        return await self._claim(self._light, self._concurrency - self.in_flight)

    async def _claim_heavy(self) -> int:
        running = sum(1 for f in self._flights.values() if f.job.queue == QueueName.HEAVY)
        return await self._claim((QueueName.HEAVY,), min(self._concurrency - self.in_flight, self._heavy_cap - running))

    async def _claim(self, queues: Sequence[QueueName], limit: int) -> int:
        if limit <= 0 or not queues:
            return 0
        asked_at = asyncio.get_running_loop().time()
        claimed = await self._store.claim(queues, worker=self._worker_id, limit=limit)
        for job in claimed:
            self._launch(job, asked_at)
        return len(claimed)

    def _launch(self, job: ClaimedJob, asked_at: float) -> None:
        flight = _Flight(job)
        previous = [f for f in self._flights.values() if f.job.id == job.id]
        self._flights[job.lock_token] = flight
        self._renew(flight, asked_at)
        flight.task = asyncio.create_task(self._fly(flight, previous), name=f"job-{job.id}")

    async def _fly(self, flight: _Flight, previous: Sequence[_Flight]) -> None:
        job = flight.job
        try:
            for earlier in previous:
                await self._ground(earlier)
            await self._runner.run(job)
        except asyncio.CancelledError:
            # لغو فقط از همین کلاس می‌آید: lease از دست رفته، یا مهلت خاموشی تمام شده است
            if flight.lost:
                log.warning("job_cancelled_after_lost_lease", job_id=str(job.id), kind=job.kind)
            else:
                await self._release(job)
        except DATABASE_TROUBLE:
            log.warning("job_settlement_failed", job_id=str(job.id), kind=job.kind, exc_info=True)
        finally:
            if flight.expiry is not None:
                flight.expiry.cancel()
            del self._flights[job.lock_token]
            self._event.set()

    async def _release(self, job: ClaimedJob) -> None:
        try:
            outcome = await self._runner.release(job)
        except DATABASE_TROUBLE:  # پس از پایان lease درو همین کار را می‌کند
            log.warning("job_release_failed", job_id=str(job.id), kind=job.kind, exc_info=True)
        else:
            log.info("job_released_on_shutdown", job_id=str(job.id), kind=job.kind, outcome=outcome.value)

    # ---------------------------------------------------------------- lease و خاموشی

    def _renew(self, flight: _Flight, asked_at: float) -> None:
        """lease از لحظهٔ پرسیدن شمرده می‌شود، نه از رسیدن پاسخ؛ پس این‌جا زودتر از پایگاه داده تمام می‌شود."""
        if flight.expiry is not None:
            flight.expiry.cancel()
        when = asked_at + self._store.lease.total_seconds()
        flight.expiry = asyncio.get_running_loop().call_at(when, self._lose, flight)

    @staticmethod
    def _lose(flight: _Flight) -> None:
        """این برداشت دیگر صاحب کار نیست: ادامهٔ تماس شبکه‌ای‌اش با اجرای کارگر دیگر هم‌زمان می‌شد."""
        if not flight.task.done():
            flight.lost = True
            flight.task.cancel()

    async def _ground(self, flight: _Flight) -> None:
        """پایان یک برداشت کنارگذاشته‌شده. کاری که نتیجه‌اش ثبت شده فقط چند لحظه مهلت می‌خواهد؛ بقیه لغو می‌شوند."""
        await asyncio.wait([flight.task], timeout=_SETTLING_S)
        self._lose(flight)
        await asyncio.wait([flight.task], timeout=_RELEASE_S)

    async def _heartbeat(self) -> None:
        now, every = asyncio.get_running_loop().time, self._store.lease.total_seconds() / _BEATS_PER_LEASE
        due = now() + every
        while True:
            await asyncio.sleep(max(0.0, due - now()))
            due = now() + every  # از آغاز همین تمدید؛ تمدیدی که در انتظار پاسخ ماند بعدی را عقب نمی‌اندازد
            try:
                await self.beat()
            except DATABASE_TROUBLE as exc:
                log.warning("heartbeat_failed", error=type(exc).__name__, jobs=len(self._flights))

    async def beat(self) -> None:
        """یک تمدید. کاری که مال این کارگر نیست لغو می‌شود تا تماس شبکه‌ای دو بار هم‌زمان ادامه پیدا نکند.

        تمدیدی که تا پایان lease موفق نشود هم همین معنا را دارد: درو کار را به کارگر دیگری داده است (`_lose` از
        `expiry`).
        """
        held = dict(self._flights)
        if not held:
            return
        asked_at = asyncio.get_running_loop().time()
        patience = self._store.lease.total_seconds() / _BEATS_PER_LEASE  # پاسخ دیررس جای تمدید بعدی را نمی‌گیرد
        async with asyncio.timeout(patience):
            lost = await self._store.heartbeat({token: f.job.id for token, f in held.items()})
        for token, flight in held.items():
            if token not in lost and not flight.task.done():
                self._renew(flight, asked_at)
        # کاری که همین لحظه خودمان به صف برگرداندیم هم توکن ندارد؛ مهلت کوتاه این دو را جدا می‌کند
        await asyncio.gather(*(self._ground(held[token]) for token in lost if token in held))

    async def _land(self) -> None:
        tasks = [f.task for f in self._flights.values()]
        if not tasks:
            return
        log.info("worker_draining", jobs=len(tasks), grace_s=self._grace.total_seconds())
        _, late = await asyncio.wait(tasks, timeout=self._grace.total_seconds())
        for task in late:
            task.cancel()
        if late:
            await asyncio.wait(late, timeout=_RELEASE_S)


async def run_worker_once(
    store: JobStore,
    runner: JobRunner,
    *,
    worker_id: str,
    queues: Collection[QueueName] = tuple(QueueName),
    limit: int = 100,
) -> list[JobRun]:
    """گردانندهٔ قطعی آزمون: یک برداشت و اجرای پشت‌سرهم همان‌ها، بی حلقه، بی heartbeat و بی انتظار."""
    claimed = await store.claim(tuple(queues), worker=worker_id, limit=limit)
    return [JobRun(job, await runner.run(job)) for job in claimed]
