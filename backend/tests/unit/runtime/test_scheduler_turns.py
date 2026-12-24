"""زمان‌بند بی پایگاه داده: نوبت‌ها، ردیف خراب و کارهای سیستمی (INV-OPS-05، INV-JOB-07)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, get_args, override
from uuid import UUID, uuid4

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError
from structlog.testing import capture_logs
from tests.support.runtime_fakes import FakeJobStore, Rows, Script, engine, soon

from hesabketab.kernel.jobs import loop as loop_module
from hesabketab.kernel.jobs import scheduler as scheduler_module
from hesabketab.kernel.jobs.cron import CronError, JalaliFilter, cron_next, due_turn, fires_too_often, matches_jalali
from hesabketab.kernel.jobs.scheduler import Scheduler, run_scheduler_once
from hesabketab.kernel.jobs.schedules import next_turn
from hesabketab.kernel.jobs.store import JobStore
from hesabketab.kernel.jobs.system_tasks import PURGE_BATCH, SystemTask, TaskResult, kernel_tasks

NOW = datetime(2026, 12, 23, 9, 2, tzinfo=UTC)
DAILY, TEHRAN = "30 7 * * *", "Asia/Tehran"  # 04:00 UTC
TODAY = NOW.replace(hour=4, minute=0)
DOWN = OperationalError("SELECT 1", {}, Exception())


def row(cron: str = DAILY, fire_at: datetime = TODAY, rule: str | None = None) -> Any:
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        kind="core.test.note",
        cron=cron,
        timezone=TEHRAN,
        jalali_filter=rule,
        next_fire_at=fire_at,
        now=NOW,
    )


class Schedules(FakeJobStore):
    """ردیف‌های سررسیده در حافظه؛ برگشت تراکنش هم شبیه‌سازی می‌شود."""

    def __init__(self, *due: Any, refuse: Sequence[UUID] = (), batch: int = 100) -> None:
        super().__init__()
        self.due = list(due)
        self.fired: list[tuple[UUID, datetime, datetime, bool]] = []
        self._refuse = set(refuse)
        self._batch = batch

    @override
    @asynccontextmanager
    async def begin(self) -> AsyncIterator[Any]:
        before = (list(self.due), list(self.fired))
        try:
            yield self
        except BaseException:
            self.due, self.fired = before
            raise

    async def execute(self, statement: Any, params: Any) -> Any:
        self._maybe_fail()
        return Rows([r for r in self.due if r.id not in params["skip"]][: self._batch])

    async def scalar(self, statement: Any, params: dict[str, Any]) -> UUID | None:
        schedule_id, at, following, fire = (
            params[f"p_{name}"] for name in ("schedule_id", "fire_at", "next_fire_at", "fire")
        )
        if schedule_id in self._refuse:
            raise IntegrityError("x", {}, Exception())
        self.fired.append((schedule_id, at, following, fire))
        if following > NOW:
            self.due = [r for r in self.due if r.id != schedule_id]
        return uuid4() if fire else None


@pytest.mark.inv("INV-OPS-05")
async def test_a_missed_schedule_fires_once_and_moves_past_now() -> None:
    late = row(fire_at=NOW.replace(day=3, hour=4, minute=0))
    store = Schedules(late)
    run = await run_scheduler_once(store, worker_id="s")
    assert len(run.fired) == 1
    assert store.fired == [(late.id, late.next_fire_at, datetime(2026, 12, 24, 4, tzinfo=UTC), True)]


async def test_a_filtered_schedule_only_looks_at_its_days() -> None:
    """۱۴۰۵/۱۰/۰۱ همان ۲۰۲۶-۱۲-۲۲ است؛ نوبت امروز (دوم دی) رد می‌شود و نوبت جامانده از یکم اجرا."""
    skipped = row(rule="month_start")
    missed = row(rule="month_start", fire_at=datetime(2026, 12, 20, 4, tzinfo=UTC))
    store = Schedules(skipped, missed)
    run = await run_scheduler_once(store, worker_id="s")
    assert (len(run.fired), run.skipped) == (1, 1)
    first, after = datetime(2026, 12, 22, 4, tzinfo=UTC), datetime(2026, 12, 24, 4, tzinfo=UTC)
    assert store.fired == [
        (skipped.id, skipped.next_fire_at, after, False),
        (missed.id, missed.next_fire_at, first, False),
        (missed.id, first, after, True),
    ]


@pytest.mark.parametrize("batch", [100, 2])
async def test_broken_rows_are_set_aside(batch: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler_module, "_BATCH", batch)
    """خراب‌ها یک دستهٔ کامل را هم پر کنند، جلوی بقیه را نمی‌گیرند."""
    never, refused, good = row("0 0 31 9 *"), row(), [row(), row(), row()]
    store = Schedules(never, refused, *good, refuse=[refused.id], batch=batch)
    with capture_logs() as logs:
        run = await run_scheduler_once(store, worker_id="s")
    errors = {e["schedule_id"]: e["error"] for e in logs if e["event"] == "schedule_invalid"}
    assert errors == {str(never.id): "CronError", str(refused.id): "IntegrityError"}
    assert run.invalid == 2
    fired = [i for i, *_ in store.fired]
    assert len(fired) == len(set(fired)) == len(run.fired)  # دستهٔ برگشته دو بار شمرده نمی‌شود
    assert set(fired) == {r.id for r in good}


@pytest.mark.parametrize("rule", [None, "month_end"])
async def test_an_unknown_zone_sets_only_its_own_row_aside(rule: str | None) -> None:
    nowhere, good = row(rule=rule), row()
    nowhere.timezone = "Asia/Nowhere"
    run = await run_scheduler_once(store := Schedules(nowhere, good), worker_id="s")
    assert (len(run.fired), run.invalid, [i for i, *_ in store.fired]) == (1, 1, [good.id])


async def test_any_failure_to_compute_a_turn_stays_with_its_row(monkeypatch: pytest.MonkeyPatch) -> None:
    broken, good = row("5 4 * * *"), row()

    def due(cron: str, *args: Any, **kwargs: Any) -> Any:
        if cron == broken.cron:
            raise RecursionError
        return due_turn(cron, *args, **kwargs)

    monkeypatch.setattr(scheduler_module, "due_turn", due)
    run = await run_scheduler_once(store := Schedules(broken, good), worker_id="s")
    assert (run.invalid, [i for i, *_ in store.fired]) == (1, [good.id])


async def test_an_outage_is_not_a_broken_schedule() -> None:
    store = Schedules(row())
    store.trouble = [DOWN]
    with pytest.raises(OperationalError):
        await run_scheduler_once(store, worker_id="s")
    assert store.fired == []


@pytest.mark.parametrize(
    ("cron", "zone"),
    [("* * * *", TEHRAN), ("* * * * * *", TEHRAN), ("61 * * * *", TEHRAN), ("0 0 31 9 *", TEHRAN)]
    + [(DAILY, zone) for zone in ("Mars/X", "", "../x", "localtime", "posixrules", "Factory", "right/UTC")],
)
def test_bad_expressions_are_one_error(cron: str, zone: str) -> None:
    with pytest.raises(CronError):
        cron_next(cron, zone, NOW)
    with pytest.raises(CronError):
        next_turn(cron, zone, now=NOW, last_fired_at=None)
    if cron == DAILY:  # نام منطقه؛ این دو هم پیش از cron آن را می‌خوانند
        with pytest.raises(CronError):
            due_turn(cron, zone, "month_end", fire_at=NOW, now=NOW)
        with pytest.raises(CronError):
            matches_jalali(NOW, zone, "month_end")


@pytest.mark.parametrize(
    ("cron", "crowded"),
    [
        ("*/15 * * * *", False),
        ("*/14 * * * *", True),  # ۵۶ و سپس ۰
        ("* * * * *", True),
        ("0,45 7 * * *", False),
        ("7,21 3 1 1 *", True),  # سالی یک روز، ولی دو نوبت با چهارده دقیقه فاصله
        ("59,0 0,23 * * *", True),  # مرز نیمه‌شب
        ("5,55 9 * * *", False),  # ۵۵ و ۵ ساعت بعد هیچ‌گاه پشت هم نیستند
        ("0 0 29 2 *", False),
    ],
)
def test_the_distance_of_two_turns(cron: str, crowded: bool) -> None:
    assert fires_too_often(cron, TEHRAN, NOW, minimum=timedelta(minutes=15)) is crowded


def test_the_filters_know_the_leap_year() -> None:
    """۱۴۰۳ کبیسه است: آخر سال ۳۰ اسفند (۲۰۲۵-۰۳-۲۰) و ۱۴۰۴ عادی: ۲۹ اسفند (۲۰۲۶-۰۳-۲۰)."""
    for day, rules in {
        "2025-03-19": set[str](),
        "2025-03-20": {"month_end", "year_end"},
        "2025-03-21": {"month_start", "year_start"},
        "2026-03-20": {"month_end", "year_end"},
        "2026-12-21": {"month_end"},
        "2026-12-22": {"month_start"},
    }.items():
        noon = datetime.fromisoformat(f"{day}T08:30:00+00:00")
        matched = {rule for rule in get_args(JalaliFilter) if matches_jalali(noon, TEHRAN, rule)}
        assert matched == rules, day
    # ۲۱:۰۰ UTC در تهران ۰۰:۳۰ فردا است
    assert matches_jalali(datetime(2026, 12, 21, 21, tzinfo=UTC), TEHRAN, "month_start")
    assert matches_jalali(NOW, TEHRAN, None)
    with pytest.raises(CronError, match="filter"):
        due_turn(DAILY, TEHRAN, "weekly", fire_at=NOW, now=NOW)  # type: ignore[arg-type]


def test_an_edited_schedule_never_repeats_its_last_turn() -> None:
    last = NOW + timedelta(hours=3)
    assert next_turn("0 * * * *", "UTC", now=NOW, last_fired_at=last) > last
    assert next_turn("0 * * * *", "UTC", now=NOW, last_fired_at=NOW - timedelta(days=1)) == NOW.replace(
        hour=10, minute=0
    )


# ---------------------------------------------------------------- کارهای سیستمی


def task(run: Any, name: str = "ops.test") -> SystemTask:
    return SystemTask(name, timedelta(seconds=30), run)


def store_of(answers: dict[str, list[Any]] | None = None) -> tuple[JobStore, Script]:
    """پاسخ‌های داده‌شده زودتر از پیش‌فرض‌ها جور می‌شوند."""
    defaults: dict[str, list[Any]] = {
        "schedule_due": [Rows([])],
        "DELETE FROM core.system_task_run": [[]],
        "INSERT INTO core.system_task_run": [NOW, None],
        "UPDATE core.system_task_run": [None],
    }
    dispatcher, script = engine((answers or {}) | {k: v for k, v in defaults.items() if k not in (answers or {})})
    return JobStore(dispatcher), script


@pytest.mark.inv("INV-JOB-07")
async def test_a_system_task_runs_once_per_turn_and_its_failure_is_recorded() -> None:
    async def fine(store: JobStore) -> TaskResult:
        return {"count": 3}

    async def broken(store: JobStore) -> TaskResult:
        raise ValueError("شمارهٔ ملی ۰۰۱۲۳۴۵۶۷۸")

    store, script = store_of()
    assert (await run_scheduler_once(store, [task(fine)], worker_id="s")).tasks == ["ops.test"]
    assert (await run_scheduler_once(store, [task(fine)], worker_id="s")).tasks == []  # نوبت را نمونهٔ دیگری برداشت
    [finish] = script.params("UPDATE core.system")
    assert (finish["outcome"], finish["detail"]) == ("succeeded", '{"count":3}')

    store, script = store_of()
    assert (await run_scheduler_once(store, [task(broken)], worker_id="s")).tasks == ["ops.test"]
    [finish] = script.params("UPDATE core.system")
    assert (finish["outcome"], finish["detail"]) == ("failed", '{"error":"ValueError"}')

    store, _ = store_of({"UPDATE core.system_task_run": [DOWN]})
    assert (await run_scheduler_once(store, [task(fine)], worker_id="s")).tasks == []


async def test_a_long_task_does_not_delay_the_schedules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scheduler_module, "_jittered", lambda: 0.005)
    monkeypatch.setattr(scheduler_module, "TICK_S", 0.05)
    monkeypatch.setattr(loop_module, "POLL_S", 0.005)
    started: list[str] = []
    clock = [0.0]

    async def endless(store: JobStore) -> TaskResult:
        started.append("endless")
        await asyncio.Event().wait()
        return {}

    async def short(store: JobStore) -> TaskResult:
        started.append("short")
        return {}

    store, script = store_of({"INSERT INTO core.system_task_run": [NOW]})
    tasks, stop = [task(endless, "ops.endless"), task(short, "ops.short")], asyncio.Event()
    running = asyncio.create_task(Scheduler(store, tasks, worker_id="s", monotonic=lambda: clock[0]).run(stop))
    await soon(lambda: len(script.params("schedule_due")) > 5)
    assert sorted(started) == ["endless", "short"]  # تا نیمهٔ فاصله دوباره پرسیده نمی‌شود
    clock[0] += 16
    await soon(lambda: started.count("short") == 2)
    assert started.count("endless") == 1  # هنوز در حال اجراست
    stop.set()
    async with asyncio.timeout(3):
        await running


async def test_the_kernel_tasks_report_what_they_did() -> None:
    names = {d: {t.name for t in kernel_tasks(d)} for d in ("saas", "onprem")}  # type: ignore[arg-type]
    assert names["onprem"] - names["saas"] == {"ops.clock_guard"}
    tasks = {t.name: t for t in kernel_tasks("onprem", delivered=["core.audit_feed", "sales.feed"])}

    store, script = store_of(
        {"job_reap_expired": [4, 0], "purge_ephemeral": [{"job": PURGE_BATCH, "otp": 1}, {"job": 7}]}
    )
    with capture_logs() as logs:
        assert await tasks["ops.reap_leases"].run(store) == {"reaped": 4}
        assert await tasks["ops.reap_leases"].run(store) == {"reaped": 0}
    assert [entry["event"] for entry in logs] == ["leases_reaped"]
    assert await tasks["maintenance.purge_ephemeral"].run(store) == {"job": PURGE_BATCH + 7, "otp": 1}
    assert len(script.params("purge_ephemeral")) == 2

    old = NOW - timedelta(minutes=7)
    store, _ = store_of(
        {
            "SELECT now()": [NOW],
            "core.outbox_delivery": [Rows([("core.audit_feed", 3, 0, NOW), ("sales.feed", 0, 2, None)])],
            "FROM core.job": [[("default", 9, old)]],
        }
    )
    with capture_logs() as logs:
        report = await tasks["ops.outbox_lag_check"].run(store)
    assert report["queue:default"] == {"waiting": 9, "lag_s": 420}
    [warning] = [entry for entry in logs if entry["event"] == "queue_lag"]
    assert set(warning["late"]) == {"queue:default", "subscriber:sales.feed"}  # دیرکرد، یا تحویل مرده


@pytest.mark.parametrize(
    ("minutes", "delivered", "warned", "noted"),
    [(6, True, False, False), (61, True, True, False), (6, False, False, False), (61, False, False, True)],
)
async def test_each_subscriber_has_its_own_limit(minutes: int, delivered: bool, warned: bool, noted: bool) -> None:
    """`uplink` یک ساعت مهلت دارد (۰۱ §۸ سناریوی ۴) و تا رساننده ندارد هشدار همیشگی نمی‌سازد."""
    names = ["uplink", "core.audit_feed"] if delivered else ["core.audit_feed"]
    [check] = [t for t in kernel_tasks("saas", delivered=names) if t.name == "ops.outbox_lag_check"]
    old, fresh = NOW - timedelta(minutes=minutes), NOW - timedelta(seconds=5)
    store, _ = store_of(
        {
            "SELECT now()": [NOW],
            "core.outbox_delivery": [Rows([("uplink", 4, 0, old), ("core.audit_feed", 1, 0, fresh)])],
            "FROM core.job": [[]],
        }
    )
    with capture_logs() as logs:
        report = await check.run(store)
    assert report["subscriber:uplink"] == {"waiting": 4, "dead": 0, "lag_s": minutes * 60, "delivered": delivered}
    events = {e["event"]: e for e in logs}
    assert ("queue_lag" in events, "subscribers_without_a_dispatcher" in events) == (warned, noted)
    if noted:
        assert events["subscribers_without_a_dispatcher"]["log_level"] == "info"
