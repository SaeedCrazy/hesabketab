"""مسیرهای `/core/jobs` و `/core/schedules` از لبهٔ واقعی HTTP تا پایگاه داده."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator, Callable
from typing import Any
from uuid import uuid4

import httpx
import pytest
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.runtime import Bench, Note, bench, expire_lease, job_row, leave_effect, make_due, rows, spec
from tests.support.tenants import SeedTenant, add_member, ctx_for, set_status

from hesabketab.core.api.jobs import MAX_ENABLED_SCHEDULES, JobError, JobService
from hesabketab.core.http import jobs as http_jobs
from hesabketab.kernel.context import Principal, TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import CATALOG, ErrorCode, ProblemError
from hesabketab.kernel.jobs import JobContext, JobFailed, JobRegistry, ScheduleService
from hesabketab.kernel.jobs.registry import UnknownJobKindError
from hesabketab.kernel.jobs.runner import _InvalidPayloadError, problem_code
from hesabketab.kernel.jobs.store import JobStore
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.sse import SseHub, configure_sse_hub
from hesabketab.kernel.sse.hub import Subscription

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]
JOBS, SCHEDULES = "/api/v1/core/jobs", "/api/v1/core/schedules"
ALL = {"core.job.read", "core.job.read_all", "core.job.cancel", "core.job.manage", "core.schedule.manage"}
Allow = Callable[..., Any]


async def handle(uow: UnitOfWork, payload: Note, job: JobContext) -> Any:
    if payload.text == "شکست":
        raise JobFailed("core.entitlement.limit_reached", {"limit": "100000"})
    return await leave_effect(uow, payload, job)


REPORT = spec(handle, kind="core.test.report", schedulable=True)
INTERNAL = spec(kind="core.test.internal")


@pytest.fixture
async def edge(app_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[EdgeUnderTest]:
    monkeypatch.setattr(http_jobs._schedules, "_kinds", JobRegistry([REPORT, INTERNAL]))
    async with serving(app_settings) as served:
        yield served


@pytest.fixture
def b(db: Database, db_router: DbRouter) -> Bench:
    return bench(db, db_router, REPORT, INTERNAL)


@pytest.fixture
async def api(edge: EdgeUnderTest, tenant_a: SeedTenant, allow_permissions: Allow) -> httpx.AsyncClient:
    allow_permissions(ALL)
    return await edge.client(tenant_a.owner)


def code_of(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


# ---------------------------------------------------------------- دیدن


async def test_a_job_shows_its_result_and_its_error(api: httpx.AsyncClient, b: Bench, tenant_a: SeedTenant) -> None:
    good, bad = await b.enqueue(tenant_a, REPORT, "سلام"), await b.enqueue(tenant_a, REPORT, "شکست")
    await b.work()
    body = (await api.get(f"{JOBS}/{good}")).json()
    assert (body["status"], body["result"], body["error"]) == ("succeeded", {"text": "سلام"}, None)
    assert (body["kind"], body["attempts"], body["created_by"]) == (REPORT.kind, 1, str(tenant_a.owner.user_id))
    assert body["started_at"].endswith("Z")
    body = (await api.get(f"{JOBS}/{bad}")).json()
    assert body["status"] == "failed"
    assert body["error"] == {
        "code": "core.entitlement.limit_reached",
        "params": {"limit": "100000"},
    }  # نه نام کارگر، نه نوع خطا
    assert "payload" not in body


async def test_reading_shows_own_jobs_and_read_all_shows_every_job(
    edge: EdgeUnderTest, b: Bench, db: Database, tenant_a: SeedTenant, allow_permissions: Allow
) -> None:
    clerk = add_member(db, tenant_a, "صندوقدار")
    mine, theirs = await b.enqueue(clerk, REPORT), await b.enqueue(tenant_a, REPORT)
    allow_permissions({"core.job.read"})
    clerk_api = await edge.client(clerk)
    listed = (await clerk_api.get(JOBS)).json()["data"]
    assert [j["id"] for j in listed] == [str(mine)]
    assert code_of(await clerk_api.get(f"{JOBS}/{theirs}")) == (404, "core.job.not_found")
    allow_permissions({"core.job.read", "core.job.read_all"})
    listed = (await clerk_api.get(JOBS)).json()["data"]
    assert [j["id"] for j in listed] == [str(theirs), str(mine)]
    assert (await clerk_api.get(f"{JOBS}/{theirs}")).status_code == 200


@pytest.mark.parametrize(
    "caller", [Principal("device", None, device_id=uuid4()), Principal("system", None)], ids=["device", "system"]
)
async def test_a_caller_without_a_user_never_gets_the_jobs_of_others(
    b: Bench, tenant_a: SeedTenant, allow_permissions: Allow, caller: Principal
) -> None:
    """گواهی بی کاربر «کارهای خودم» ندارد؛ نبودِ شناسه نباید «همهٔ کارها» معنا شود."""
    job = await b.enqueue(tenant_a, REPORT)
    service, ctx = JobService(), ctx_for(tenant_a.owner, principal=caller)
    allow_permissions(ALL - {"core.job.read_all"})
    for act in (service.visible, lambda uow: service.get(uow, job), lambda uow: service.cancel(uow, job)):
        with pytest.raises(ProblemError) as refused:
            async with unit_of_work(ctx, TxMode.WRITE) as uow:
                await act(uow)
        assert refused.value.code is ErrorCode.AUTH_FORBIDDEN
    allow_permissions(ALL)
    async with unit_of_work(ctx, TxMode.READ) as uow:
        assert (await service.get(uow, job)).id == job


async def test_the_list_filters_and_pages(api: httpx.AsyncClient, b: Bench, tenant_a: SeedTenant) -> None:
    ids = [str(await b.enqueue(tenant_a, REPORT, "شکست" if i == 2 else "")) for i in range(5)]
    await b.work()
    failed = (await api.get(JOBS, params={"status": "failed"})).json()
    assert [j["id"] for j in failed["data"]] == [ids[2]]
    first = (await api.get(JOBS, params={"limit": 2, "kind": REPORT.kind})).json()
    second = (
        await api.get(JOBS, params={"limit": 2, "kind": REPORT.kind, "cursor": first["page"]["next_cursor"]})
    ).json()
    assert [j["id"] for j in first["data"] + second["data"]] == ids[:0:-1]
    assert code_of(await api.get(JOBS, params={"status": "lost"}))[0] == 422


@pytest.mark.inv("INV-JOB-08")
async def test_a_job_of_an_inactive_tenant_says_why_it_waits(
    api: httpx.AsyncClient, b: Bench, db: Database, tenant_a: SeedTenant
) -> None:
    waiting = await b.enqueue(tenant_a, REPORT)
    assert (await api.get(f"{JOBS}/{waiting}")).json()["blocked_reason"] is None
    set_status(db, tenant_a, TenantStatus.READ_ONLY)
    assert (await api.get(f"{JOBS}/{waiting}")).json()["blocked_reason"] == "tenant_read_only"
    listed = (await api.get(JOBS)).json()["data"]
    assert [j["blocked_reason"] for j in listed] == ["tenant_read_only"]


async def test_permissions_and_tenants_are_separate(
    edge: EdgeUnderTest, b: Bench, tenant_a: SeedTenant, tenant_b: SeedTenant, allow_permissions: Allow
) -> None:
    foreign = await b.enqueue(tenant_b, REPORT)
    allow_permissions(ALL)
    api = await edge.client(tenant_a.owner)
    created = await (await edge.client(tenant_b.owner)).post(SCHEDULES, json=SCHEDULE)
    other = created.json()["id"]
    assert (await api.get(JOBS)).json()["data"] == []
    for response in (
        await api.get(f"{JOBS}/{foreign}"),
        await api.post(f"{JOBS}/{foreign}/cancel"),
        await api.post(f"{JOBS}/{foreign}/requeue"),
    ):
        assert code_of(response) == (404, "core.job.not_found")
    response = await api.patch(f"{SCHEDULES}/{other}", json={"is_enabled": False}, headers={"If-Match": '"1"'})
    assert code_of(response) == (404, "core.schedule.not_found")
    assert (await api.get(SCHEDULES)).json()["data"] == []
    allow_permissions({"core.job.read"})
    for response in (
        await api.post(f"{JOBS}/{foreign}/cancel"),
        await api.post(f"{JOBS}/{foreign}/requeue"),
        await api.get(SCHEDULES),
        await api.post(SCHEDULES, json=SCHEDULE),
        await api.patch(f"{SCHEDULES}/{other}", json={}, headers={"If-Match": '"1"'}),
    ):
        assert code_of(response) == (403, "core.auth.forbidden")
    allow_permissions(set())
    assert code_of(await api.get(JOBS)) == (403, "core.auth.forbidden")
    assert code_of(await api.get(f"{JOBS}/{foreign}")) == (403, "core.auth.forbidden")


# ---------------------------------------------------------------- لغو و اجرای دوباره


async def test_cancel_a_waiting_job(api: httpx.AsyncClient, b: Bench, db: Database, tenant_a: SeedTenant) -> None:
    job_id = await b.enqueue(tenant_a, REPORT)
    key = {"Idempotency-Key": uuid4().hex}
    first = await api.post(f"{JOBS}/{job_id}/cancel", headers=key)
    assert (first.status_code, first.json()["status"]) == (200, "cancelled")
    replay = await api.post(f"{JOBS}/{job_id}/cancel", headers=key)
    assert (replay.json(), replay.headers["idempotent-replayed"]) == (first.json(), "true")
    assert (await api.post(f"{JOBS}/{job_id}/cancel")).json()["status"] == "cancelled"  # لغو دوباره بی‌اثر است
    assert await b.work() == []
    audits = rows(db, "SELECT details, actor_user_id FROM core.audit_log WHERE action = 'core.job.cancel'")
    assert [a["actor_user_id"] for a in audits] == [tenant_a.owner.user_id]
    done = await b.enqueue(tenant_a, REPORT)
    await b.work()
    assert code_of(await api.post(f"{JOBS}/{done}/cancel")) == (409, "core.job.state_invalid")


async def test_a_running_job_is_not_cancelled(api: httpx.AsyncClient, b: Bench, tenant_a: SeedTenant) -> None:
    job_id = await b.enqueue(tenant_a, REPORT)
    await b.claim()
    assert code_of(await api.post(f"{JOBS}/{job_id}/cancel")) == (409, "core.job.state_invalid")


@pytest.mark.inv("INV-JOB-04")
async def test_requeue_starts_the_attempts_again(
    api: httpx.AsyncClient, b: Bench, db: Database, tenant_a: SeedTenant
) -> None:
    job_id = await b.enqueue(tenant_a, REPORT, "شکست")
    assert code_of(await api.post(f"{JOBS}/{job_id}/requeue")) == (409, "core.job.state_invalid")
    await b.work()
    key = {"Idempotency-Key": uuid4().hex}
    response = await api.post(f"{JOBS}/{job_id}/requeue", headers=key)
    body = response.json()
    assert (body["status"], body["attempts"], body["finished_at"]) == ("queued", 0, None)
    assert (await api.post(f"{JOBS}/{job_id}/requeue", headers=key)).headers["idempotent-replayed"] == "true"
    make_due(db, job_id)
    await b.work()
    assert job_row(db, job_id)["attempts"] == 1
    [audit] = rows(db, "SELECT details FROM core.audit_log WHERE action = 'core.job.requeue'")
    assert audit["details"]


@pytest.mark.inv("INV-JOB-05")
async def test_requeue_of_a_job_that_was_queued_again(
    api: httpx.AsyncClient, b: Bench, db: Database, tenant_a: SeedTenant
) -> None:
    old = await b.enqueue(tenant_a, REPORT, "شکست", dedupe_key="monthly")
    await b.work()
    again = await b.enqueue(tenant_a, REPORT, dedupe_key="monthly")
    refused = await api.post(f"{JOBS}/{old}/requeue")
    assert code_of(refused) == (409, "core.job.already_queued")
    assert refused.json()["detail"].startswith("همین کار دوباره ساخته شده")
    assert (job_row(db, old)["status"], job_row(db, again)["status"]) == ("failed", "queued")
    await b.work()
    assert (await api.post(f"{JOBS}/{old}/requeue")).status_code == 200


async def test_the_creator_hears_every_change_of_the_job(
    api: httpx.AsyncClient, b: Bench, db: Database, tenant_a: SeedTenant, allow_permissions: Allow
) -> None:
    """لغو، اجرای دوباره و مرگ با درو؛ آغاز و پایان اجرا را خود کارگر خبر می‌دهد."""
    clerk = add_member(db, tenant_a, "صندوقدار")
    hub = SseHub()
    before = configure_sse_hub(hub)
    try:
        async with hub.running():
            mine = hub.subscribe(tenant_a.id, clerk.user_id, ["jobs"])
            other = hub.subscribe(tenant_a.id, tenant_a.owner.user_id, ["jobs"])
            async with mine as heard, other as silent:
                first = await b.enqueue(clerk, REPORT)
                await api.post(f"{JOBS}/{first}/cancel")
                second = await b.enqueue(clerk, REPORT, "شکست")
                await b.work()
                await api.post(f"{JOBS}/{second}/requeue")
                dead = await b.enqueue(clerk, spec(kind=REPORT.kind, max_attempts=1))
                assert dead in {j.id for j in await b.claim()}
                expire_lease(db, dead)
                await JobStore(b.router.dispatcher).reap()
                assert job_row(db, dead)["status"] == "dead"
                await b.work()
                keys = [json.loads(chunk.split(b"data: ")[1])["key"] for chunk in drained(heard)]
                assert keys == [str(first), str(second), str(dead)]
                assert drained(silent) == []
    finally:
        configure_sse_hub(before)


def drained(subscription: Subscription) -> list[bytes]:
    chunks = []
    while not subscription.queue.empty():
        chunk = subscription.queue.get_nowait()
        assert chunk is not None
        chunks.append(chunk)
    return chunks


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ({"code": "tenant_suspended"}, ("core.tenant.read_only", {"status": "suspended"})),
        ({"code": "tenant_archived"}, ("core.tenant.archived", {"status": "archived"})),
        ({"code": "lease_expired", "worker": "w"}, ("core.job.worker_lost", {})),
        ({"code": "core.job.already_queued", "params": {"x": "9"}}, ("core.job.already_queued", {"x": "9"})),
        ({"code": "no_such_code", "params": {"x": "1"}}, ("core.internal.unexpected", {})),
        ({}, ("core.internal.unexpected", {})),
    ],
)
def test_every_shown_error_has_a_text(stored: dict[str, Any], shown: tuple[str, dict[str, Any]]) -> None:
    error = JobError.of(stored)
    assert (error.code, error.params) == shown
    definition = CATALOG[ErrorCode(error.code)]
    assert all((definition.title_fa, definition.title_en, definition.detail_fa, definition.detail_en))


def test_every_code_the_runtime_stores_is_known(db: Database) -> None:
    """کدهایی که runner و `core.job_reap_expired` در `last_error` می‌نویسند."""
    [source] = rows(db, "SELECT pg_get_functiondef('core.job_reap_expired'::regproc) AS sql")
    literals = set(re.findall(r"'code', CASE WHEN p.paused THEN '(tenant_)' .*? ELSE '(\w+)' END", source["sql"]))
    assert literals == {("tenant_", "lease_expired")}  # کد تازه در SQL باید در `JobError.of` هم بیاید
    runner = {
        problem_code(exc)
        for exc in (
            UnknownJobKindError("x"),
            _InvalidPayloadError(),
            ValueError(),
            ProblemError(ErrorCode.JOB_NOT_FOUND),
        )
    } | {ErrorCode.JOB_INTERRUPTED.value}
    assert all(JobError.of({"code": code}).code == code for code in runner)


# ---------------------------------------------------------------- زمان‌بندی


SCHEDULE: dict[str, Any] = {
    "code": "user.monthly_report",
    "kind": REPORT.kind,
    "cron": "30  7 * * *",
    "jalali_filter": "month_end",
    "payload": {"text": "گزارش ماه"},
}


async def test_create_and_list_a_schedule(api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant) -> None:
    key = {"Idempotency-Key": uuid4().hex}
    first = await api.post(SCHEDULES, json=SCHEDULE, headers=key)
    body = first.json()
    assert (first.status_code, first.headers["etag"], body["row_version"]) == (201, '"1"', 1)
    assert (body["cron"], body["timezone"], body["jalali_filter"]) == ("30 7 * * *", "Asia/Tehran", "month_end")
    assert body["next_fire_at"].endswith("T04:00:00Z")  # ۷:۳۰ تهران
    assert (await api.post(SCHEDULES, json=SCHEDULE, headers=key)).headers["idempotent-replayed"] == "true"
    assert code_of(await api.post(SCHEDULES, json=SCHEDULE)) == (409, "core.schedule.code_taken")
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.job_schedule (tenant_id, code, kind, queue, cron, next_fire_at, is_system)"
            " VALUES (%s, 'core.system', 'core.test.internal', 'default', '0 0 * * *', now(), true)",
            (tenant_a.id,),
        )
    listed = (await api.get(SCHEDULES)).json()["data"]
    assert [s["code"] for s in listed] == ["user.monthly_report"]  # زمان‌بندی سامانه دیده نمی‌شود
    [stored] = rows(db, "SELECT created_by, queue, max_attempts FROM core.job_schedule WHERE NOT is_system")
    assert stored == {"created_by": tenant_a.owner.user_id, "queue": "default", "max_attempts": 10}


@pytest.mark.parametrize(
    ("change", "pointer", "code"),
    [
        ({"kind": "core.test.internal"}, "/kind", "core.schedule.kind_invalid"),
        ({"kind": "core.test.missing"}, "/kind", "core.schedule.kind_invalid"),
        ({"cron": "* * *"}, "/cron", "core.schedule.cron_invalid"),
        ({"cron": "0 0 31 2 *"}, "/cron", "core.schedule.cron_invalid"),
        ({"timezone": "Asia/Nowhere"}, "/cron", "core.schedule.cron_invalid"),
        ({"payload": {"text": 5}}, "/payload/text", "core.validation.invalid"),
        ({"payload": {"other": "x"}}, "/payload/other", "core.validation.invalid"),
        ({"jalali_filter": "week_end"}, "/jalali_filter", "core.validation.choice"),
        ({"timezone": "localtime"}, "/cron", "core.schedule.cron_invalid"),
        ({"cron": "*/10 * * * *"}, "/cron", "core.schedule.too_frequent"),
        ({"code": "Bad Code"}, "/code", "core.validation.pattern"),
        ({"code": "core.audit.verify"}, "/code", "core.validation.pattern"),
        ({"code": "userx.report"}, "/code", "core.validation.pattern"),
    ],
)
async def test_a_wrong_schedule_is_refused_at_once(
    api: httpx.AsyncClient, change: dict[str, Any], pointer: str, code: str
) -> None:
    response = await api.post(SCHEDULES, json=SCHEDULE | change)
    assert code_of(response) == (422, "core.validation.failed")
    assert [(e["pointer"], e["code"]) for e in response.json()["errors"]] == [(pointer, code)]


async def test_change_a_schedule(api: httpx.AsyncClient, db: Database) -> None:
    created = (await api.post(SCHEDULES, json=SCHEDULE)).json()
    url = f"{SCHEDULES}/{created['id']}"
    assert code_of(await api.patch(url, json={"is_enabled": False}))[0] == 428
    headers = {"If-Match": '"1"', "Idempotency-Key": uuid4().hex}
    off = await api.patch(url, json={"is_enabled": False}, headers=headers)
    assert (off.status_code, off.json()["is_enabled"], off.headers["etag"]) == (200, False, '"2"')
    replay = await api.patch(url, json={"is_enabled": False}, headers=headers)  # پاسخ در راه گم شده بود
    assert (replay.status_code, replay.json(), replay.headers["etag"]) == (200, off.json(), '"2"')
    assert replay.headers["idempotent-replayed"] == "true"
    assert code_of(await api.patch(url, json={"is_enabled": True}, headers={"If-Match": '"1"'}))[0] == 412
    with db.admin() as conn:  # یک ماه خاموش بود
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("UPDATE core.job_schedule SET next_fire_at = now() - interval '30 days'")
    on = await api.patch(url, json={"is_enabled": True, "jalali_filter": None}, headers={"If-Match": '"2"'})
    assert (on.json()["is_enabled"], on.json()["jalali_filter"]) == (True, None)
    [row] = rows(db, "SELECT next_fire_at > now() AS ahead FROM core.job_schedule")
    assert row["ahead"]  # نوبت‌های زمان خاموشی جبران نمی‌شوند
    version = on.headers["etag"]
    moved = await api.patch(url, json={"cron": "0 8 * * *", "timezone": "UTC"}, headers={"If-Match": version})
    assert moved.json()["next_fire_at"].endswith("T08:00:00Z")
    same = await api.patch(url, json={"cron": "0 8 * * *"}, headers={"If-Match": moved.headers["etag"]})
    assert same.headers["etag"] == moved.headers["etag"]
    refused = await api.patch(url, json={"payload": {"text": 1}}, headers={"If-Match": moved.headers["etag"]})
    assert code_of(refused) == (422, "core.validation.failed")
    for name in ("code", "kind"):
        response = await api.patch(url, json={name: "x.y"}, headers={"If-Match": moved.headers["etag"]})
        assert code_of(response) == (422, "core.validation.failed")
    actions = rows(db, "SELECT details FROM core.audit_log WHERE action = 'core.schedule.manage'")
    assert len(actions) == 4  # ساخت و سه تغییر؛ درخواست بی‌تغییر ردیفی نمی‌سازد


async def test_a_kind_that_is_not_schedulable_can_only_be_switched_off(
    api: httpx.AsyncClient, db: Database, db_router: DbRouter, tenant_a: SeedTenant
) -> None:
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        schedule_id = await ScheduleService(JobRegistry([INTERNAL])).ensure(
            uow, code="core.internal_close", kind=INTERNAL.kind, cron="0 3 * * *", is_system=False
        )
    url = f"{SCHEDULES}/{schedule_id}"
    changes: list[dict[str, Any]] = [
        {"cron": "* * * * *"},
        {"timezone": "UTC"},
        {"jalali_filter": "year_end"},
        {"payload": {"text": "x"}},
        {"is_enabled": False, "cron": "0 4 * * *"},
    ]
    for change in changes:
        response = await api.patch(url, json=change, headers={"If-Match": '"1"'})
        assert [(e["pointer"], e["code"]) for e in response.json()["errors"]] == [
            ("/kind", "core.schedule.kind_invalid")
        ], change
    off = await api.patch(url, json={"is_enabled": False}, headers={"If-Match": '"1"'})
    assert off.status_code == 200
    on = await api.patch(url, json={"is_enabled": True}, headers={"If-Match": '"2"'})
    assert code_of(on) == (422, "core.validation.failed")
    crowded = await api.post(SCHEDULES, json=SCHEDULE)
    response = await api.patch(
        f"{SCHEDULES}/{crowded.json()['id']}", json={"cron": "* * * * *"}, headers={"If-Match": '"1"'}
    )
    assert [e["code"] for e in response.json()["errors"]] == ["core.schedule.too_frequent"]


async def test_the_number_of_active_schedules_is_limited(
    api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    """دو درخواست هم‌زمان هم از سقف نمی‌گذرند؛ زمان‌بندی خاموش، سیستمی و مستأجر دیگر شمرده نمی‌شود."""
    with db.admin() as conn:
        for tenant, prefix, count, enabled, system in (
            (tenant_a, "user.on", MAX_ENABLED_SCHEDULES - 1, True, False),
            (tenant_a, "user.off", 5, False, False),
            (tenant_a, "core.sys", 5, True, True),
            (tenant_b, "user.on", 60, True, False),
        ):
            conn.execute(
                "INSERT INTO core.job_schedule"
                " (tenant_id, code, kind, queue, cron, next_fire_at, is_enabled, is_system)"
                " SELECT %s, %s || n, %s, 'default', '0 0 * * *', now() + interval '1 day', %s, %s"
                "   FROM generate_series(1, %s) AS n",
                (tenant.id, prefix, REPORT.kind, enabled, system, count),
            )
    answers = await asyncio.gather(*(api.post(SCHEDULES, json=SCHEDULE | {"code": f"user.last{i}"}) for i in range(4)))
    assert sorted(a.status_code for a in answers) == [201, 409, 409, 409]
    refused = next(a for a in answers if a.status_code == 409).json()
    assert (refused["code"], refused["params"]) == ("core.schedule.limit_reached", {"limit": MAX_ENABLED_SCHEDULES})
    off = await api.post(SCHEDULES, json=SCHEDULE | {"code": "user.sleeping", "is_enabled": False})
    assert off.status_code == 201
    url = f"{SCHEDULES}/{off.json()['id']}"
    assert (await api.patch(url, json={"is_enabled": True}, headers={"If-Match": '"1"'})).json()["code"] == (
        "core.schedule.limit_reached"
    )
    [on] = [a.json() for a in answers if a.status_code == 201]  # خود ردیف روشن در سقف شمرده نمی‌شود
    moved = await api.patch(f"{SCHEDULES}/{on['id']}", json={"cron": "0 9 * * *"}, headers={"If-Match": '"1"'})
    assert moved.status_code == 200


async def test_a_system_schedule_is_out_of_reach(api: httpx.AsyncClient, db: Database, tenant_a: SeedTenant) -> None:
    schedule_id = uuid4()
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.job_schedule (tenant_id, id, code, kind, queue, cron, next_fire_at, is_system)"
            " VALUES (%s, %s, 'core.system', 'core.test.internal', 'default', '0 0 * * *', now(), true)",
            (tenant_a.id, schedule_id),
        )
    response = await api.patch(f"{SCHEDULES}/{schedule_id}", json={"is_enabled": False}, headers={"If-Match": '"1"'})
    assert code_of(response) == (404, "core.schedule.not_found")
