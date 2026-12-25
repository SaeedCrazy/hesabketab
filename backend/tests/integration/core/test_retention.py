"""دورهٔ نگهداری، توقیف قانونی و پاک‌سازی روزانه (INV-RET-01، 02، 04، 05)."""

from __future__ import annotations

import asyncio
import os
import re
import time
from collections.abc import AsyncIterator, Collection, Iterator, Mapping
from datetime import datetime, timedelta
from typing import Any, override
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import text
from tests.support.attachments import PDF, once
from tests.support.authz import StandingRole
from tests.support.database import Database
from tests.support.exporting import Installation
from tests.support.http import EdgeUnderTest, serving
from tests.support.notifications import offer_sms
from tests.support.runtime import Bench, bench, job_row, make_due, rows
from tests.support.tenancy import wired
from tests.support.tenants import Member, SeedTenant, add_member, ctx_for, just_now, set_status

from hesabketab.core.api import retention as retention_api
from hesabketab.core.api.attachments import AttachmentService, OwnerRef
from hesabketab.core.api.retention_hooks import RetentionHook
from hesabketab.core.domain.retention import SHARED_PURGE
from hesabketab.core.infra.notifications import NotificationRepository
from hesabketab.core.jobs import retention as job_module
from hesabketab.core.jobs.attachments import ATTACHMENT_SCAN
from hesabketab.core.jobs.retention import RETENTION_PURGE, PurgeIn, PurgeJob
from hesabketab.kernel.context import TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.jobs import JobQueue

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]
PERIODS, HOLDS = "/api/v1/core/retention-overrides", "/api/v1/core/legal-holds"
NOW_OR_NEVER = {"If-None-Match": "*"}


@pytest.fixture
async def edge(home: Installation, db_router: DbRouter, real_authorizer: None) -> AsyncIterator[EdgeUnderTest]:
    async with serving(home.settings) as running:
        yield running


@pytest.fixture
def cleaner(db: Database, db_router: DbRouter) -> Iterator[Bench]:
    with wired():
        yield bench(db, db_router, RETENTION_PURGE, ATTACHMENT_SCAN)


async def purge(cleaner: Bench, tenant: SeedTenant) -> dict[str, Any]:
    async with unit_of_work(ctx_for(tenant.owner), TxMode.WRITE) as uow:
        job_id = await JobQueue().enqueue(uow, RETENTION_PURGE, PurgeIn())
    assert job_id is not None
    await cleaner.work()
    row = job_row(cleaner.db, job_id)
    assert row["status"] == "succeeded", row["last_error"]
    result: dict[str, Any] = row["result"]
    return result


def note(db: Database, tenant: SeedTenant, days: int, **changes: Any) -> UUID:
    """اعلانی که `days` روز پیش ساخته شده است."""
    values = {
        "id": uuid7(), "tenant_id": tenant.id, "recipient_user_id": tenant.owner.user_id, "category": "core.system",
        "channel": "sms", "template_code": offer_sms(db), "locale": "fa-IR", "recipient_address": "09120000000",
        "params": '{"text": "نمونه", "_sms_parts": 2}', "status": "sent", "resource_type": None, "resource_id": None,
    } | changes  # fmt: skip
    names = ", ".join(values)
    marks = ", ".join(f"%({name})s" for name in values)
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            f"INSERT INTO core.notification ({names}, created_at)"
            f" VALUES ({marks}, now() - make_interval(days => %(days)s))",
            values | {"days": days},
        )
    return UUID(str(values["id"]))


def age(db: Database, attachment_id: UUID, days: int) -> None:
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "UPDATE core.attachment SET created_at = now() - make_interval(days => %s) WHERE id = %s",
            (days, attachment_id),
        )


def left(db: Database, ids: Collection[UUID]) -> set[UUID]:
    return {row["id"] for row in rows(db, "SELECT id FROM core.notification WHERE id = ANY(%s)", list(ids))}


async def held(api: httpx.AsyncClient, **target: Any) -> str:
    body = {"reason": "دستور دادگاه"} | target
    answer = await api.post(HOLDS, json=body, headers={"Idempotency-Key": uuid4().hex})
    assert answer.status_code == 201, answer.text
    return str(answer.json()["id"])


async def freed(api: httpx.AsyncClient, hold: str) -> None:
    answer = await api.post(f"{HOLDS}/{hold}/release")
    assert answer.status_code == 200, answer.text


# ---------------------------------------------------------------- دوره


@pytest.mark.inv("INV-RET-01")
@pytest.mark.inv("INV-RET-05")
async def test_a_period_stays_between_the_limits_and_the_law_is_not_a_choice(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = await edge.client(tenant_a.owner)
    listed = {c["code"]: c for c in (await api.get(PERIODS)).json()["classes"]}
    assert (listed["notification"]["default_days"], listed["notification"]["min_days"]) == (365, 30)
    assert listed["audit_log"]["legal"]
    idle = {"idempotency", "migration_upload", "offboarded_tenant"}  # هیچ پاک‌سازی‌ای این دوره‌ها را نمی‌خواند
    assert idle & listed.keys() == set()
    for code, days, status, error in (
        ("audit_log", 4000, 409, "core.retention.legal_class"),
        ("accounting_records", 4000, 409, "core.retention.legal_class"),
        ("notification", 29, 422, "core.retention.period_out_of_range"),
        ("attachment", 100, 422, "core.retention.period_out_of_range"),
        ("nothing_like_this", 100, 404, "core.resource.not_found"),
        ("migration_upload", 100, 404, "core.resource.not_found"),
    ):
        answer = await api.put(f"{PERIODS}/{code}", json={"days": days}, headers=NOW_OR_NEVER)
        assert (answer.status_code, answer.json()["code"]) == (status, error), code
    # تنها کلاس با سقف مال دستیار است؛ تا قلاب پاک‌سازی آن نیاید پذیرفته نمی‌شود
    chats = f"{PERIODS}/assistant_conversation"
    assert (await api.put(chats, json={"days": 90}, headers=NOW_OR_NEVER)).status_code == 404
    monkeypatch.setattr(retention_api, "_followed", lambda: SHARED_PURGE | {"assistant_conversation"})
    [kind] = [c for c in (await api.get(PERIODS)).json()["classes"] if c["max_days"] is not None]
    over = await api.put(chats, json={"days": kind["max_days"] + 1}, headers=NOW_OR_NEVER)
    assert (kind["code"], over.json()["code"]) == ("assistant_conversation", "core.retention.period_out_of_range")
    assert (await api.put(f"{PERIODS}/notification", json={"days": "60"}, headers=NOW_OR_NEVER)).status_code == 422
    assert rows(db, "SELECT 1 FROM core.retention_override") == []


async def test_a_period_is_changed_with_its_version(db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest) -> None:
    api, path = await edge.client(tenant_a.owner), f"{PERIODS}/notification"
    assert (await api.put(path, json={"days": 60})).status_code == 428
    first = await api.put(path, json={"days": 60}, headers=NOW_OR_NEVER)
    assert (first.status_code, first.json()["override_days"], first.json()["row_version"]) == (200, 60, 1), first.text
    assert (await api.put(path, json={"days": 90}, headers=NOW_OR_NEVER)).status_code == 412
    second = await api.put(path, json={"days": 90}, headers={"If-Match": '"1"'})
    assert (second.status_code, second.json()["override_days"], second.json()["row_version"]) == (200, 90, 2)
    assert (await api.put(path, json={"days": 91}, headers={"If-Match": '"1"'})).status_code == 412
    trail = rows(
        db, "SELECT details::jsonb AS d FROM core.audit_log WHERE action = 'core.retention.changed' ORDER BY seq"
    )
    assert [t["d"] for t in trail] == [
        {"class": "notification", "days": 60, "before": 365}, {"class": "notification", "days": 90, "before": 60},
    ]  # fmt: skip


async def test_the_shared_purge_follows_exactly_these_periods(db: Database) -> None:
    """هر دوره‌ای که مشتری می‌تواند بگذارد باید چیزی را زودتر یا دیرتر پاک کند؛ این‌جا سهم پاک‌سازی مشترک سلول."""
    [body] = rows(db, "SELECT pg_get_functiondef('core.purge_ephemeral(integer)'::regprocedure) AS sql")
    assert set(re.findall(r"retention_period\([^,]+, '(\w+)'\)", body["sql"])) == SHARED_PURGE


# ---------------------------------------------------------------- پاک‌سازی


@pytest.mark.inv("INV-RET-04")
async def test_the_nightly_run_deletes_only_what_is_old_enough(
    home: Installation, tenant_a: SeedTenant, tenant_b: SeedTenant, cleaner: Bench
) -> None:
    db = home.db
    old, young = note(db, tenant_a, 400), note(db, tenant_a, 300)
    waiting = [note(db, tenant_a, 400, status=status) for status in ("pending", "sending")]
    neighbour = note(db, tenant_b, 400)
    with db.admin() as conn:  # دورهٔ کوتاه‌تر همسایه به این کسب‌وکار ربطی ندارد
        conn.execute(
            "INSERT INTO core.retention_override (tenant_id, class_code, period, set_by)"
            " VALUES (%s, 'notification', interval '30 days', %s)",
            (tenant_b.id, tenant_b.owner.user_id),
        )
    async with home.serving():
        result = await purge(cleaner, tenant_a)
    assert result == {
        "status": "done", "purged": {"core.notification": 1, "core.attachment": 0, "core.tenant_export": 0},
    }  # fmt: skip
    assert left(db, [old, young, *waiting, neighbour]) == {young, *waiting, neighbour}


async def test_a_shorter_period_works_from_the_next_run(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, cleaner: Bench
) -> None:
    young = note(home.db, tenant_a, 40)
    await purge(cleaner, tenant_a)
    assert left(home.db, [young]) == {young}
    api = await edge.client(tenant_a.owner)
    assert (await api.put(f"{PERIODS}/notification", json={"days": 30}, headers=NOW_OR_NEVER)).status_code == 200
    await purge(cleaner, tenant_a)
    assert left(home.db, [young]) == set()


async def test_the_sms_credit_does_not_grow_after_a_purge(
    home: Installation, tenant_a: SeedTenant, cleaner: Bench
) -> None:
    """اعتبار داده‌شده یک جمع پیوسته است؛ اگر مصرف ردیف‌های پاک‌شده فراموش می‌شد، مشتری دوباره همان را داشت."""
    db = home.db
    old = [note(db, tenant_a, 400) for _ in range(3)]
    note(db, tenant_a, 1)
    note(db, tenant_a, 400, category="core.security")  # پیام امنیتی از اعتبار کم نمی‌شود

    async def used() -> int:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
            return (await NotificationRepository().credit(uow, prepaid=True)).used

    async with home.serving():
        before = await used()
        assert before == 8
        await purge(cleaner, tenant_a)
        assert left(db, old) == set()
        assert await used() == before
        old.append(note(db, tenant_a, 400))
        await purge(cleaner, tenant_a)
        assert await used() == before + 2
    assert rows(db, "SELECT purged_parts FROM core.sms_usage")[0]["purged_parts"] == 8


async def test_a_full_batch_goes_on_in_another_job(
    home: Installation, tenant_a: SeedTenant, cleaner: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [note(home.db, tenant_a, 400 + n) for n in range(5)]
    monkeypatch.setattr(RETENTION_PURGE.handler, "_batch", 2)
    monkeypatch.setattr(job_module, "_CONTINUE", timedelta(0))
    async with home.serving():
        await purge(cleaner, tenant_a)
    assert left(home.db, ids) == set()
    done = rows(home.db, "SELECT status, result FROM core.job WHERE kind = 'core.retention.purge' ORDER BY created_at")
    assert [d["result"]["purged"]["core.notification"] for d in done] == [2, 2, 1]


async def test_an_old_attachment_goes_with_its_content(
    home: Installation, tenant_a: SeedTenant, cleaner: Bench
) -> None:
    """پیوست سند قطعی، پیوست سند زیر توقیف و پیوست جوان می‌ماند."""
    db, files, owners = home.db, AttachmentService(), {}
    async with home.serving():
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            for name in ("free", "linked", "posted", "person", "young"):
                stored = await files.upload(uow, stream=once(PDF + name.encode()), file_name=f"{name}.pdf")
                owners[name] = (stored.id, OwnerRef("parties.party", uuid7()))
        for name in ("linked", "posted", "person"):
            async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
                await files.link(uow, *owners[name])
                if name == "posted":
                    await files.lock_links(uow, owners[name][1])
        with db.admin() as conn:
            conn.execute(
                "INSERT INTO core.legal_hold (tenant_id, scope, subject_type, subject_id, reason, placed_by)"
                " VALUES (%s, 'subject', 'party', %s, 'پروندهٔ دادگاه', %s)",
                (tenant_a.id, owners["person"][1].id, tenant_a.owner.user_id),
            )
        for name in owners.keys() - {"young"}:
            age(db, owners[name][0], 4000)
        assert (await purge(cleaner, tenant_a))["purged"]["core.attachment"] == 2
        assert (await purge(cleaner, tenant_a))["purged"]["core.attachment"] == 0
    states = {row["id"]: row["status"] for row in rows(db, "SELECT id, status FROM core.attachment")}
    assert {name for name, (id_, _) in owners.items() if states[id_] == "deleted"} == {"free", "linked"}
    assert {path.name for path in home.objects(tenant_a.id)} == {
        str(owners[name][0]) for name in ("posted", "person", "young")
    }
    trail = rows(db, "SELECT resource_id FROM core.audit_log WHERE action = 'core.attachment.purged'")
    assert {t["resource_id"] for t in trail} == {owners["free"][0], owners["linked"][0]}


async def test_an_attachment_of_another_class_is_left_to_its_module(
    home: Installation, tenant_a: SeedTenant, cleaner: Bench
) -> None:
    """مدرک حسابداری و پروندهٔ انتقال داده دورهٔ «پیوست» را ندارند: یکی از پایان سال مالی است و دیگری از بسته شدن کار."""
    stored: dict[str, UUID] = {}
    async with home.serving():
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            for cls in ("attachment", "accounting_records", "migration_upload"):
                made = await AttachmentService().upload(uow, stream=once(PDF + cls.encode()), file_name=f"{cls}.pdf")
                stored[cls] = made.id
        with home.db.admin() as conn:
            conn.execute("SET LOCAL session_replication_role = replica")
            for cls, id_ in stored.items():
                conn.execute("UPDATE core.attachment SET retention_class = %s WHERE id = %s", (cls, id_))
        for id_ in stored.values():
            age(home.db, id_, 4000)
        assert (await purge(cleaner, tenant_a))["purged"]["core.attachment"] == 1
    left_over = rows(home.db, "SELECT retention_class FROM core.attachment WHERE status <> 'deleted'")
    assert {row["retention_class"] for row in left_over} == {"accounting_records", "migration_upload"}


@pytest.mark.inv("INV-RET-01")
async def test_a_legal_class_is_never_given_to_the_hook_of_a_module(
    home: Installation, tenant_a: SeedTenant, cleaner: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    class Careless(RetentionHook):
        module = "careless"

        @override
        def classes(self) -> Mapping[str, str]:
            return {"ledger.journal": "accounting_records", "x.log": "audit_log", "x.note": "notification"}

        @override
        async def purge_expired(self, uow: UnitOfWork, *, cls: str, cutoff: datetime, limit: int) -> int:
            asked.append(cls)
            return 0

    monkeypatch.setattr(job_module, "_hooks", lambda: [Careless()])
    async with home.serving():
        assert (await purge(cleaner, tenant_a))["purged"] == {"careless.notification": 0}
    assert asked == ["notification"]


async def test_a_shorter_period_reaches_the_packages_that_are_there(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, cleaner: Bench
) -> None:
    """مهلت بسته هنگام ساختش ۳۰ روز نوشته شده است؛ دورهٔ تازه همان بسته را هم می‌گیرد."""
    kept = {days: uuid7() for days in (2, 9)}
    with home.db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        for days, id_ in kept.items():
            conn.execute(
                "INSERT INTO core.tenant_export (tenant_id, id, purpose, status, requested_by, object_key, sha256,"
                " manifest, signature, signing_key_id, encryption_key_ref, created_at, completed_at, expires_at)"
                " VALUES (%(tenant)s, %(id)s, 'backup', 'completed', %(user)s, %(key)s, sha256('x'), '{}', 'x', 'k',"
                " 'r',"
                " now() - make_interval(days => %(days)s), now() - make_interval(days => %(days)s),"
                " now() + make_interval(days => 30 - %(days)s))",
                {"tenant": tenant_a.id, "id": id_, "user": tenant_a.owner.user_id, "days": days,
                 "key": f"t/{tenant_a.id}/exports/{id_}.hkx"},
            )  # fmt: skip
    assert (await purge(cleaner, tenant_a))["purged"]["core.tenant_export"] == 0
    api = await edge.client(tenant_a.owner)
    assert (await api.put(f"{PERIODS}/tenant_export", json={"days": 7}, headers=NOW_OR_NEVER)).status_code == 200
    assert (await purge(cleaner, tenant_a))["purged"]["core.tenant_export"] == 1
    states = rows(home.db, "SELECT id, status FROM core.tenant_export")
    assert {row["id"]: row["status"] for row in states} == {kept[2]: "completed", kept[9]: "expired"}


async def test_the_remains_of_a_killed_export_are_swept(
    home: Installation, tenant_a: SeedTenant, cleaner: Bench
) -> None:
    folder = home.folder / "objects" / "t" / str(tenant_a.id) / "exports"
    folder.mkdir(parents=True)
    old, fresh = folder / f"{uuid7()}.hkx", folder / f"{uuid7()}.hkx"
    for file in (old, fresh):
        file.write_bytes(b"x")
    yesterday = time.time() - 2 * 86_400
    os.utime(old, (yesterday, yesterday))
    async with home.serving():
        await purge(cleaner, tenant_a)
    assert home.objects(tenant_a.id) == [fresh]  # صدوری که همین حالا ساخته می‌شود


@pytest.mark.inv("INV-JOB-08")
async def test_nothing_is_deleted_while_a_business_may_only_read(
    home: Installation, tenant_a: SeedTenant, cleaner: Bench
) -> None:
    old = note(home.db, tenant_a, 400)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        job_id = await JobQueue().enqueue(uow, RETENTION_PURGE, PurgeIn())
    assert job_id is not None
    async with home.serving():
        for status in (TenantStatus.READ_ONLY, TenantStatus.SUSPENDED, TenantStatus.EXPORTING):
            set_status(home.db, tenant_a, status)
            await cleaner.work()
            row = job_row(home.db, job_id)
            assert (row["status"], row["attempts"], left(home.db, [old])) == ("queued", 0, {old})
        set_status(home.db, tenant_a, TenantStatus.ACTIVE)
        make_due(home.db, job_id)
        await cleaner.work()
    assert left(home.db, [old]) == set()


# ---------------------------------------------------------------- توقیف


@pytest.mark.inv("INV-RET-02")
@pytest.mark.inv("INV-RET-04")
async def test_a_legal_hold_stops_the_deletion_until_it_is_released(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, cleaner: Bench
) -> None:
    db, clerk = home.db, add_member(home.db, tenant_a, "کارمند")
    record = uuid7()
    mine = note(db, tenant_a, 400, recipient_user_id=clerk.user_id)
    about = note(db, tenant_a, 400, resource_type="parties.party", resource_id=record)
    other = note(db, tenant_a, 400)
    api = await edge.client(tenant_a.owner)
    whole = await held(api, scope="tenant")
    company = await held(api, scope="company", company_id=str(tenant_a.company_id))
    person = await held(api, scope="subject", subject_type="user", subject_id=str(clerk.user_id))
    paper = await held(api, scope="resource", resource_type="parties.party", resource_id=str(record))
    assert await purge(cleaner, tenant_a) == {"status": "on_hold"}
    await freed(api, whole)
    assert await purge(cleaner, tenant_a) == {"status": "on_hold"}  # ردیف اعلان شرکت ندارد؛ احتیاط می‌کنیم
    await freed(api, company)
    await purge(cleaner, tenant_a)
    assert left(db, [mine, about, other]) == {mine, about}
    await freed(api, person)
    await freed(api, paper)
    await purge(cleaner, tenant_a)
    assert left(db, [mine, about]) == set()
    again = await api.post(f"{HOLDS}/{paper}/release")
    assert (again.status_code, again.json()["code"]) == (409, "core.legal_hold.fixed")
    trail = rows(db, "SELECT action, reason FROM core.audit_log WHERE action LIKE 'core.legal_hold.%%' ORDER BY seq")
    assert [t["action"].rpartition(".")[2] for t in trail] == ["placed"] * 4 + ["released"] * 4
    assert trail[0]["reason"] == "دستور دادگاه"


@pytest.mark.inv("INV-RET-02")
async def test_a_hold_that_arrives_during_a_purge_waits_for_it(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest
) -> None:
    """پس از پاسخ «توقیف شد» هیچ ردیفی پاک نمی‌شود: یا پاک‌سازی پیش از آن تمام شده یا توقیف را می‌بیند."""
    note(home.db, tenant_a, 400)
    api = await edge.client(tenant_a.owner)
    reached, go_on = asyncio.Event(), asyncio.Event()

    async def purging() -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await PurgeJob()(uow, PurgeIn(), None)  # type: ignore[arg-type]
            reached.set()
            await go_on.wait()

    async with home.serving():
        running = asyncio.create_task(purging())
        try:
            await asyncio.wait_for(reached.wait(), 10)
            placing = asyncio.create_task(held(api, scope="tenant"))
            await asyncio.sleep(0.5)
            assert not placing.done()
        finally:
            go_on.set()
            await running
        await asyncio.wait_for(placing, 10)
        later = note(home.db, tenant_a, 400)
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            assert await PurgeJob()(uow, PurgeIn(), None) == {"status": "on_hold"}  # type: ignore[arg-type]
        assert left(home.db, [later]) == {later}


@pytest.mark.parametrize(
    "body",
    [
        {"scope": "tenant", "reason": "کم"},
        {"scope": "tenant", "reason": "\u200c \u200c \u200c \u200c"},
        {"scope": "tenant", "reason": "دستور دادگاه", "company_id": str(uuid4())},
        {"scope": "company", "reason": "دستور دادگاه"},
        {"scope": "resource", "reason": "دستور دادگاه", "resource_type": "parties.party"},
        {"scope": "subject", "reason": "دستور دادگاه", "subject_id": str(uuid4())},
        {"scope": "galaxy", "reason": "دستور دادگاه"},
    ],
)
async def test_a_hold_names_exactly_its_target(body: dict[str, Any], tenant_a: SeedTenant, edge: EdgeUnderTest) -> None:
    api = await edge.client(tenant_a.owner)
    assert (await api.post(HOLDS, json=body, headers={"Idempotency-Key": uuid4().hex})).status_code == 422


async def test_each_part_needs_its_own_right(
    home: Installation, tenant_a: SeedTenant, tenant_b: SeedTenant, edge: EdgeUnderTest, members_can: StandingRole
) -> None:
    owner = await edge.client(tenant_a.owner)
    hold = await held(owner, scope="tenant")
    clerk = add_member(home.db, tenant_a, "کارمند")
    expected = {
        frozenset({"core.member.read"}): (403, 403),
        frozenset({"core.retention.manage"}): (200, 403),
        frozenset({"core.legal_hold.manage"}): (403, 200),
    }
    for rights, (periods, holds) in expected.items():
        members_can(rights)
        api = await edge.client(clerk)
        assert ((await api.get(PERIODS)).status_code, (await api.get(HOLDS)).status_code) == (periods, holds), rights
    stale = await edge.client(tenant_a.owner, mfa_at=just_now() - timedelta(hours=2))
    assert (await stale.post(f"{HOLDS}/{hold}/release")).status_code == 401
    neighbour = await edge.client(tenant_b.owner)
    seen = await neighbour.get(HOLDS)
    assert seen.json().get("data") == [], seen.text
    assert (await neighbour.post(f"{HOLDS}/{hold}/release")).status_code == 404
    found = (await owner.get(HOLDS, params={"scope": "tenant"})).json()["data"]
    assert [h["id"] for h in found] == [hold]


async def test_the_database_refuses_an_early_delete(
    home: Installation, tenant_a: SeedTenant, db_router: DbRouter
) -> None:
    """لایهٔ دوم: حتی کدی که دوره و توقیف را نسنجد نمی‌تواند زودتر پاک کند."""
    young = note(home.db, tenant_a, 10)
    with pytest.raises(ProblemError) as error:
        async with unit_of_work(ctx_for(Member(tenant_a.ref, tenant_a.owner.user_id)), TxMode.WRITE) as uow:
            await uow.session.execute(text("DELETE FROM core.notification"))
    assert error.value.code is ErrorCode.RETENTION_PURGE_REFUSED
    assert left(home.db, [young]) == {young}
