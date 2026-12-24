"""زمان‌بند: نوبت‌های سررسیدهٔ مستأجرها و کارهای سیستمی سلول (۰۱ §۵-۶؛ INV-OPS-05، INV-JOB-07).

اجرای چند نسخه هم‌زمان بی‌خطر است: ردیف زمان‌بندی با `FOR UPDATE SKIP LOCKED` برداشته می‌شود و نوبت، کلید یکتای کار
است. نوبت‌های جاافتاده انباشته نمی‌شوند: پس از قطعی هر زمان‌بندی یک بار اجرا می‌شود و نوبت بعدی‌اش پس از اکنون است.
"""

from __future__ import annotations

import asyncio
import secrets
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, NamedTuple
from uuid import UUID

import structlog
from sqlalchemy import Row, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection

from hesabketab.kernel.jobs.cron import cron_next, due_turn
from hesabketab.kernel.jobs.functions import SCHEDULE_FIRE, on_connection
from hesabketab.kernel.jobs.loop import DATABASE_TROUBLE, poll
from hesabketab.kernel.jobs.store import JobStore
from hesabketab.kernel.jobs.system_tasks import SystemTask, SystemTaskStore
from hesabketab.kernel.time.clock import to_utc

__all__ = ["Scheduler", "SchedulerRun", "run_scheduler_once"]

TICK_S = 5.0
_JITTER_MS = 1000
_BATCH = 100
_MAX_BATCHES = 50
log = structlog.get_logger("hesabketab.jobs")

_DUE = text("""
  SELECT id, tenant_id, kind, cron, timezone, jalali_filter, next_fire_at, now() AS now
    FROM core.schedule_due(:n, CAST(:skip AS uuid[]))""")


@dataclass(slots=True)
class SchedulerRun:
    fired: list[UUID] = field(default_factory=list)  # شناسهٔ کارهای ساخته‌شده
    skipped: int = 0  # نوبتی که پالایهٔ جلالی رد کرد
    invalid: int = 0
    tasks: list[str] = field(default_factory=list)


type _Row = Row[Any]


class _Turns(NamedTuple):
    at: datetime  # آنچه در ردیف است
    due: datetime | None  # نوبتی که اکنون اجرا می‌شود؛ None یعنی پالایهٔ جلالی هیچ‌کدام را نپذیرفت
    following: datetime


def _turns(row: _Row) -> _Turns:
    at, now = to_utc(row.next_fire_at), to_utc(row.now)
    due = due_turn(row.cron, row.timezone, row.jalali_filter, fire_at=at, now=now)
    return _Turns(at, due, cron_next(row.cron, row.timezone, max(now, at)))


def _refuse(row: _Row, exc: Exception, broken: set[UUID]) -> None:
    """یک زمان‌بندی خراب جلوی بقیه را نمی‌گیرد؛ نوبتش می‌ماند تا کسی آن را درست کند."""
    broken.add(row.id)
    log.error(
        "schedule_invalid",
        schedule_id=str(row.id),
        tenant_id=str(row.tenant_id),
        error=type(exc).__name__,
        exc_info=exc,
    )


def _jittered() -> float:
    return TICK_S + secrets.randbelow(_JITTER_MS) / 1000


class Scheduler:
    def __init__(
        self,
        store: JobStore,
        tasks: Iterable[SystemTask] = (),
        *,
        worker_id: str,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._store = store
        self._tasks = tuple(tasks)
        self._runs = SystemTaskStore(store, worker_id=worker_id)
        self._monotonic = monotonic
        self._next_look: dict[str, float] = {}
        self._background: dict[str, asyncio.Task[bool]] = {}

    async def run(self, stop: asyncio.Event) -> None:
        async def step() -> bool:
            await self._fire_due(SchedulerRun())
            self._start_tasks()
            return False

        try:
            await poll("scheduler", step, stop=stop, every=_jittered)
        finally:
            if self._background:  # کار سیستمی نیمه‌کاره دوباره اجرا می‌شود؛ هر کدام در تراکنش خودش است
                await asyncio.wait(self._background.values(), timeout=TICK_S)
            for task in self._background.values():
                task.cancel()
            await asyncio.gather(*self._background.values(), return_exceptions=True)

    async def run_once(self) -> SchedulerRun:
        """یک گردش کامل و قطعی: همهٔ نوبت‌های سررسیده و سپس کارهای سیستمی."""
        report = SchedulerRun()
        await self._fire_due(report)
        for task in self._tasks:
            if await self._run_task(task):
                report.tasks.append(task.name)
        return report

    # ---------------------------------------------------------------- زمان‌بندی مستأجرها

    async def _fire_due(self, report: SchedulerRun) -> None:
        broken: set[UUID] = set()
        for _ in range(_MAX_BATCHES):
            batch, current = SchedulerRun(), None
            try:
                async with self._store.begin() as conn:
                    rows = (await conn.execute(_DUE, {"n": _BATCH, "skip": list(broken)})).all()
                    for row in rows:
                        try:
                            turns = _turns(row)
                        except Exception as exc:  # noqa: BLE001 — هر ردیفی که نوبتش حساب نمی‌شود فقط خودش می‌ماند
                            _refuse(row, exc, broken)
                            continue
                        current = row
                        await self._fire(conn, row, turns, batch)
                        current = None
            except DBAPIError as exc:
                if current is None or exc.connection_invalidated:
                    raise
                _refuse(current, exc, broken)  # همهٔ دسته برگشت؛ دوباره و این بار بی همین ردیف
                continue
            finally:
                report.invalid = len(broken)
            report.fired += batch.fired
            report.skipped += batch.skipped
            if len(rows) < _BATCH:
                return

    async def _fire(self, conn: AsyncConnection, row: _Row, turns: _Turns, report: SchedulerRun) -> None:
        async def advance(at: datetime, following: datetime, *, fire: bool) -> UUID | None:
            return await on_connection(
                conn, SCHEDULE_FIRE, p_schedule_id=row.id, p_fire_at=at, p_next_fire_at=following, p_fire=fire
            )

        if turns.due is None:
            await advance(turns.at, turns.following, fire=False)
            report.skipped += 1
            return
        if turns.due > turns.at:  # نوبت‌های پیش از آن با پالایه نمی‌خواندند
            await advance(turns.at, turns.due, fire=False)
        job_id = await advance(turns.due, turns.following, fire=True)
        log.info("schedule_fired", schedule_id=str(row.id), kind=row.kind, job_id=str(job_id) if job_id else None)
        if job_id is not None:
            report.fired.append(job_id)

    # ---------------------------------------------------------------- کارهای سیستمی

    def _start_tasks(self) -> None:
        """کار سیستمی طولانی (پاک‌سازی) نوبت مستأجرها را معطل نمی‌کند."""
        for task in self._tasks:
            running = self._background.get(task.name)
            if running is not None and not running.done():
                continue
            if self._monotonic() < self._next_look.get(task.name, 0.0):
                continue
            self._next_look[task.name] = self._monotonic() + min(task.every.total_seconds(), 60.0) / 2
            self._background[task.name] = asyncio.create_task(self._run_task(task), name=task.name)

    async def _run_task(self, task: SystemTask) -> bool:
        """False یعنی این نوبت پیش‌تر برداشته شده است. شکست یک کار ثبت می‌شود و زمان‌بند را نمی‌کشد."""
        try:
            fire_at = await self._runs.claim(task)
            if fire_at is None:
                return False
            try:
                detail = await task.run(self._store)
            except Exception as exc:
                log.error("system_task_failed", task=task.name, exc_info=True)
                await self._runs.finish(task, fire_at, outcome="failed", detail={"error": type(exc).__name__})
            else:
                await self._runs.finish(task, fire_at, outcome="succeeded", detail=detail)
        except DATABASE_TROUBLE as exc:
            log.warning("system_task_unrecorded", task=task.name, error=type(exc).__name__)
            return False
        return True


async def run_scheduler_once(store: JobStore, tasks: Iterable[SystemTask] = (), *, worker_id: str) -> SchedulerRun:
    """گردانندهٔ قطعی آزمون: یک گردش زمان‌بند، بی حلقه و بی انتظار."""
    return await Scheduler(store, tasks, worker_id=worker_id).run_once()
