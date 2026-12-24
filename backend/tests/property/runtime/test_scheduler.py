"""زمان‌بند با چند نمونهٔ هم‌زمان و هر مدت خاموشی (INV-OPS-05، INV-JOB-07) و نوبت‌های cron در برابر شاهد مستقل."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import jdatetime  # noqa: TID251 — داور آزمون
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.runtime import rows, spec
from tests.support.tenants import SeedTenant, ctx_for

from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.jobs import JobRegistry, ScheduleService
from hesabketab.kernel.jobs.cron import JalaliFilter, cron_next, due_turn, matches_jalali
from hesabketab.kernel.jobs.scheduler import run_scheduler_once
from hesabketab.kernel.jobs.store import JobStore

TEHRAN = "Asia/Tehran"
KIND = spec()
# دوره‌ای که هم سال کبیسه دارد و هم ساعت تابستانی تهران (تا شهریور ۱۴۰۱) و هم پس از آن
MOMENTS = st.integers(1_546_300_800, 1_956_528_000).map(lambda s: datetime.fromtimestamp(s, UTC))
CRONS = st.sampled_from(
    ["*/10 * * * *", "0 * * * *", "30 7 * * *", "0 0 * * *", "59 23 * * *", "15 3 * * 6", "0 0 1 * *"]
)
FILTERS: st.SearchStrategy[JalaliFilter | None] = st.sampled_from(
    [None, "month_start", "month_end", "year_start", "year_end"]
)


@pytest.mark.db
@pytest.mark.fresh_db
@pytest.mark.inv("INV-OPS-05", "INV-JOB-07")
@given(
    plan=st.lists(st.tuples(CRONS, st.integers(1, 60 * 24 * 40)), min_size=1, max_size=5),
    replicas=st.integers(2, 4),
)
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
async def test_property_at_most_once_with_replicas(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, plan: list[tuple[str, int]], replicas: int
) -> None:
    """هر مدت خاموشی یک اجرا دارد، نه یکی برای هر نوبت؛ و نوبت بعدی همیشه در آینده است."""
    service, ids = ScheduleService(JobRegistry([KIND])), []
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        for cron, _ in plan:
            code = f"t.s{uuid7().hex}"
            ids.append(await service.ensure(uow, code=code, kind=KIND.kind, cron=cron, is_system=True))
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        for schedule_id, (_, minutes) in zip(ids, plan, strict=True):
            conn.execute(
                "UPDATE core.job_schedule SET next_fire_at = date_trunc('minute', now()) - make_interval(mins => %s)"
                " WHERE id = %s",
                (minutes, schedule_id),
            )
    store = JobStore(db_router.dispatcher)
    for _ in range(2):  # گردش دوم چیزی پیدا نمی‌کند
        runs = await race(replicas, lambda i: run_scheduler_once(store, worker_id=f"s{i}"))
        assert failures(runs) == []
    state = rows(
        db,
        "SELECT s.id, s.next_fire_at > now() AS ahead, count(j.id) AS jobs, count(DISTINCT j.dedupe_key) AS keys"
        "  FROM core.job_schedule s LEFT JOIN core.job j ON j.schedule_id = s.id WHERE s.id = ANY (%s) GROUP BY s.id",
        ids,
    )
    assert {(r["ahead"], r["jobs"], r["keys"]) for r in state} == {(True, 1, 1)}
    assert len(state) == len(plan)


def _by_hand(expression: str, moment: datetime) -> bool:
    """خواندن سادهٔ همان چند شکل cron این پرونده، جدا از کتابخانه."""
    minute, hour, day, _, weekday = expression.split()
    minutes = {int(minute)} if minute.isdigit() else set(range(0, 60, int(minute.removeprefix("*/"))))
    return (
        moment.minute in minutes
        and hour in {"*", str(moment.hour)}
        and day in {"*", str(moment.day)}
        and weekday in {"*", str(moment.isoweekday() % 7)}
    )


@given(expression=CRONS, after=MOMENTS)
def test_property_the_next_turn_is_the_first_match(expression: str, after: datetime) -> None:
    turn = cron_next(expression, TEHRAN, after)
    zone = ZoneInfo(TEHRAN)
    assert turn > after
    local = turn.astimezone(zone)
    if not _by_hand(expression, local):
        # نیمه‌شب آغاز ساعت تابستانی وجود ندارد؛ نوبت همان لحظه می‌افتد، نه فردا
        assert local.utcoffset() != (turn - timedelta(minutes=1)).astimezone(zone).utcoffset()
    step = timedelta(minutes=1)
    probe = after.replace(second=0, microsecond=0) + step
    for _ in range(min(int((turn - probe) / step), 3000)):
        assert not _by_hand(expression, probe.astimezone(zone))
        probe += step


@given(moment=MOMENTS, rule=FILTERS)
def test_property_the_jalali_filter_agrees_with_jdatetime(moment: datetime, rule: JalaliFilter | None) -> None:
    day = moment.astimezone(ZoneInfo(TEHRAN)).date()
    today, tomorrow = (jdatetime.date.fromgregorian(date=d) for d in (day, day + timedelta(days=1)))
    expected = {
        None: True,
        "month_start": today.day == 1,
        "month_end": tomorrow.month != today.month,
        "year_start": (today.month, today.day) == (1, 1),
        "year_end": tomorrow.year != today.year,
    }[rule]
    assert matches_jalali(moment, TEHRAN, rule) is expected


@given(
    fire_at=MOMENTS, days=st.integers(0, 400), rule=FILTERS, expression=st.sampled_from(["0 23 * * *", "30 4 * * *"])
)
def test_property_a_filtered_turn_is_never_lost_or_early(
    fire_at: datetime, days: int, rule: JalaliFilter | None, expression: str
) -> None:
    fire_at = cron_next(expression, TEHRAN, fire_at)
    now = fire_at + timedelta(days=days)
    turn = due_turn(expression, TEHRAN, rule, fire_at=fire_at, now=now)
    daily, first = fire_at, None
    while daily <= now and first is None:
        first = daily if matches_jalali(daily, TEHRAN, rule) else None
        daily = cron_next(expression, TEHRAN, daily)
    assert turn == first
