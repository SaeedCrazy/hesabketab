"""کارهای سیستمی سلول (۰۱ §۵-۶): بی مستأجر، از کد، و هر نوبت فقط در یکی از زمان‌بندها.

نوبت، مضرب `every` از مبدأ ثابت است؛ پس همهٔ زمان‌بندها یک `fire_at` را حساب می‌کنند و `core.system_task_run` فقط به
یکی اجازه می‌دهد. نوبتی که همهٔ زمان‌بندها در آن خاموش بوده‌اند جبران نمی‌شود، چون اجرای بعدی همان کار را کامل می‌کند.

ساعت پایگاه داده که عقب برود، نوبت‌های پیش رو پیش‌تر برداشته شده‌اند و همهٔ کارهای سیستمی (و خود نگهبان ساعت) تا رسیدن
ساعت به جای پیشین خاموش می‌ماندند. پس برداشتن، ردیف‌های پایان‌یافتهٔ آینده را پاک می‌کند و همان لحظه هشدار می‌دهد.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Any

import structlog
from sqlalchemy import text

from hesabketab.kernel.canonical import canonical_json
from hesabketab.kernel.context import Principal, RequestContext, TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.jobs.functions import PURGE_EPHEMERAL, on_connection
from hesabketab.kernel.jobs.store import JobStore
from hesabketab.kernel.settings import Deployment

__all__ = ["SystemTask", "SystemTaskStore", "TaskResult", "kernel_tasks"]

log = structlog.get_logger("hesabketab.ops")
type TaskResult = Mapping[str, Any]

LAG_WARNING = timedelta(minutes=5)
LAG_LIMITS = {"subscriber:uplink": timedelta(hours=1)}  # قطعی کوتاه صفحهٔ کنترل عادی است (۰۱ §۸ سناریوی ۴)
CLOCK_TOLERANCE = timedelta(hours=48)
PURGE_BATCH = 5000
_MAX_PURGE_BATCHES = 200

# نوبت همیشه پیش از اکنون است؛ ردیفی از آینده فقط پس از عقب رفتن ساعت هست. یک دقیقه، مرز دو تراکنش هم‌زمان را رد می‌کند
_FORGET_FUTURE = text("""
  DELETE FROM core.system_task_run
   WHERE task = :task AND fire_at > now() - CAST(:every AS interval) AND finished_at IS NOT NULL
     AND greatest(fire_at, claimed_at) > now() + interval '1 minute'
  RETURNING greatest(fire_at, claimed_at) - now() AS ahead""")
_CLAIM = text("""
  INSERT INTO core.system_task_run (task, fire_at, claimed_by)
  SELECT :task, date_bin(CAST(:every AS interval), now(), TIMESTAMPTZ '2000-01-01 00:00:00+00'), :worker
  ON CONFLICT DO NOTHING
  RETURNING fire_at""")
_FINISH = text("""
  UPDATE core.system_task_run SET finished_at = now(), outcome = :outcome, detail = CAST(:detail AS jsonb)
   WHERE task = :task AND fire_at = :fire_at""")
_DELIVERY_LAG = text("""
  SELECT subscriber, count(*) FILTER (WHERE status = 'pending') AS waiting,
         count(*) FILTER (WHERE status = 'dead') AS dead,
         min(next_attempt_at) FILTER (WHERE status = 'pending' AND next_attempt_at <= now()) AS oldest
    FROM core.outbox_delivery WHERE status IN ('pending', 'dead') GROUP BY subscriber""")
_NOW = text("SELECT now()")
_CLOCK = text("SELECT max_seen_at, now() AS now FROM core.deployment_info")
_ADVANCE_CLOCK = text("UPDATE core.deployment_info SET max_seen_at = now() WHERE max_seen_at < now()")


@dataclass(frozen=True, slots=True)
class SystemTask:
    name: str
    every: timedelta
    run: Callable[[JobStore], Awaitable[TaskResult]]
    deployments: frozenset[Deployment] | None = None  # None = همه


class SystemTaskStore:
    def __init__(self, store: JobStore, *, worker_id: str) -> None:
        self._store = store
        self._worker_id = worker_id

    async def claim(self, task: SystemTask) -> datetime | None:
        async with self._store.begin() as conn:
            slot = {"task": task.name, "every": task.every}
            future = (await conn.scalars(_FORGET_FUTURE, slot)).all()
            fire_at: datetime | None = await conn.scalar(_CLAIM, slot | {"worker": self._worker_id})
        if future:
            _clock_moved_back(max(future), task=task.name)
        return fire_at

    async def finish(self, task: SystemTask, fire_at: datetime, *, outcome: str, detail: TaskResult) -> None:
        async with self._store.begin() as conn:
            await conn.execute(
                _FINISH,
                {"task": task.name, "fire_at": fire_at, "outcome": outcome, "detail": canonical_json(dict(detail))},
            )


def _clock_moved_back(behind: timedelta, **where: str) -> None:
    level = log.critical if behind > CLOCK_TOLERANCE else log.warning
    level("clock_moved_back", behind_s=int(behind.total_seconds()), **where)


async def _reap_leases(store: JobStore) -> TaskResult:
    reaped = await store.reap()
    if reaped:
        log.warning("leases_reaped", count=reaped)
    return {"reaped": reaped}


async def _purge(store: JobStore) -> TaskResult:
    """دسته‌های کوچک، هر کدام در تراکنش خودش؛ تا وقتی یک دسته پر باشد ادامه می‌دهد."""
    total: dict[str, int] = {}
    for _ in range(_MAX_PURGE_BATCHES):
        async with store.begin() as conn:
            counts = await on_connection(conn, PURGE_EPHEMERAL, p_limit=PURGE_BATCH) or {}
        for table, count in counts.items():
            total[table] = total.get(table, 0) + count
        if max(counts.values(), default=0) < PURGE_BATCH:
            break
    return total


async def _lag_check(store: JobStore, *, delivered: Collection[str]) -> TaskResult:
    """قدیمی‌ترین کار و تحویل سررسیده. هشدار روی نام رویداد لاگ `queue_lag` بسته می‌شود (`hk_outbox_lag_seconds`).

    مشترکی که این نسخه رساننده‌ای برایش ندارد (`uplink` تا فرستندهٔ واقعی) فقط گزارش می‌شود: هشداری که همیشه روشن است
    دیرکرد واقعی را می‌پوشاند.
    """
    async with store.begin() as conn:
        now: datetime = await conn.scalar(_NOW)
        deliveries = (await conn.execute(_DELIVERY_LAG)).all()
    report: dict[str, Any] = {}
    for name, waiting, oldest in await store.lag():
        report[f"queue:{name}"] = {"waiting": waiting, "lag_s": int((now - oldest).total_seconds())}
    for subscriber, waiting, dead, oldest in deliveries:
        lag = int((now - oldest).total_seconds()) if oldest else 0
        report[f"subscriber:{subscriber}"] = {
            "waiting": waiting, "dead": dead, "lag_s": lag, "delivered": subscriber in delivered,
        }  # fmt: skip
    late = {
        name: state
        for name, state in report.items()
        if state["lag_s"] >= LAG_LIMITS.get(name, LAG_WARNING).total_seconds() or state.get("dead")
    }
    if alarming := {name: state for name, state in late.items() if state.get("delivered", True)}:
        log.warning("queue_lag", late=alarming)
    if idle := {name: state for name, state in late.items() if name not in alarming}:
        log.info("subscribers_without_a_dispatcher", waiting=idle)
    return report


async def _clock_guard(_: JobStore) -> TaskResult:
    """ساعت سرور On-prem یا لبه عقب کشیده شده است؟ (۰۱ §۸ سناریوی ۷)

    `max_seen_at` فقط جلو می‌رود؛ اگر اکنون از آن عقب‌تر باشد ساعت برگشته است. نوشتن با نقش `hk_app` است، چون
    `hk_dispatcher` این ستون را فقط می‌خواند.
    """
    context = RequestContext(
        request_id="ops-clock-guard", tenant=None, principal=Principal(kind="system", user_id=None)
    )
    async with unit_of_work(context, TxMode.WRITE) as uow:
        row = (await uow.session.execute(_CLOCK)).mappings().one_or_none()
        if row is None:
            return {"checked": False}
        behind = row["max_seen_at"] - row["now"]
        if behind <= timedelta(0):
            await uow.session.execute(_ADVANCE_CLOCK)
    moved_back = max(behind, timedelta(0))
    if moved_back:
        _clock_moved_back(moved_back)
    return {"checked": True, "behind_s": int(moved_back.total_seconds())}


def kernel_tasks(deployment: Deployment, *, delivered: Collection[str] = ()) -> tuple[SystemTask, ...]:
    """`delivered`: مشترکانی که در این نسخه فرایندی رویدادشان را می‌رساند."""
    tasks = (
        SystemTask("ops.reap_leases", timedelta(seconds=30), _reap_leases),
        SystemTask("ops.outbox_lag_check", timedelta(seconds=60), partial(_lag_check, delivered=frozenset(delivered))),
        SystemTask("ops.clock_guard", timedelta(minutes=10), _clock_guard, frozenset({"onprem", "edge"})),
        SystemTask("maintenance.purge_ephemeral", timedelta(hours=1), _purge),
    )
    return tuple(t for t in tasks if t.deployments is None or deployment in t.deployments)
