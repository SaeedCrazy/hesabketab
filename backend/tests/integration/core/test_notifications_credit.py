"""ارسال پیامک: اعتبار، شکست و پاسخ گم‌شده (INV-NTF-03، INV-JOB-01). هر آزمون صف، کارگر و پایگاه دادهٔ واقعی دارد."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any
from uuid import UUID

import psycopg
import pytest
from tests.support.concurrency import race
from tests.support.database import Database
from tests.support.notifications import (
    RecordingSms,
    grant_sms_credit,
    offer_alert,
    offer_sms,
    reachable,
    serving_with,
    using_services,
)
from tests.support.runtime import Bench, bench, expire_lease, rows
from tests.support.tenants import Member, SeedTenant, add_member, ctx_for

from hesabketab.core.api.notifications import Channel, NotificationService, Recipient
from hesabketab.core.jobs.notifications import MAX_SENDS, NOTIFICATION_SEND
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.settings import Settings

pytestmark = pytest.mark.db
SERVICE = NotificationService()


@pytest.fixture
def sms(app_settings: Settings) -> Iterator[RecordingSms]:
    sender = RecordingSms()
    with using_services(serving_with(app_settings, sms=sender, prepaid=True)):
        yield sender


@pytest.fixture
def member(db: Database, tenant_a: SeedTenant) -> Member:
    offer_sms(db)
    person = add_member(db, tenant_a, "گیرنده")
    reachable(db, person)
    return person


@pytest.fixture
def desk(db: Database, db_router: DbRouter) -> Bench:
    with db.admin() as conn:  # کار مانده از آزمون دیگری که همین پایگاه را دارد
        conn.execute(
            "UPDATE core.job SET status = 'cancelled', finished_at = now()"
            " WHERE status = 'queued' AND kind = 'core.notification.send'"
        )
    return bench(db, db_router, NOTIFICATION_SEND)


async def say(member: Member, text: str = "سلام", **changes: Any) -> UUID:
    notice: dict[str, Any] = {"category": "core.system", "template_code": "core.test_notice"}
    async with unit_of_work(ctx_for(member), TxMode.WRITE) as uow:
        ids = await SERVICE.notify(
            uow,
            params={"text": text},
            recipients=[Recipient(user_id=member.user_id)],
            channels={Channel.SMS},
            **notice | changes,
        )
    (sent,) = ids
    return sent


async def alert(db: Database, member: Member) -> UUID:
    return await say(member, "ورود", category="core.security", template_code=offer_alert(db))


def expire(db: Database, notification_id: UUID) -> None:
    with db.admin() as conn:
        conn.execute(
            "UPDATE core.notification SET expires_at = now() - interval '1 s' WHERE id = %s", (notification_id,)
        )


def suspend(db: Database, member: Member) -> None:
    with db.admin() as conn:
        conn.execute("UPDATE core.tenant_membership SET status = 'suspended' WHERE user_id = %s", (member.user_id,))


def row(db: Database, notification_id: UUID) -> dict[str, Any]:
    (found,) = rows(db, "SELECT * FROM core.notification WHERE id = %s", notification_id)
    return found


def told_owner(db: Database, tenant: SeedTenant, template: str) -> list[dict[str, Any]]:
    sql = (
        "SELECT rendered_body, channel, params, resource_type, resource_id"
        " FROM core.notification WHERE tenant_id = %s AND template_code = %s"
        " AND recipient_user_id = %s ORDER BY created_at"
    )
    return rows(db, sql, tenant.id, template, tenant.owner.user_id)


def due(db: Database, tenant: SeedTenant) -> None:
    with db.admin() as conn:
        conn.execute("UPDATE core.job SET run_after = now() WHERE tenant_id = %s AND status = 'queued'", (tenant.id,))


async def test_an_sms_goes_once_and_its_parts_are_counted(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 10)
    sent = await say(member, "ا" * 80)
    await desk.work()
    assert [key for key, _, _ in sms.sent] == [str(sent)]
    found = row(db, sent)
    assert (found["status"], found["provider"], found["attempts"]) == ("sent", "recorder", 1)
    assert found["params"]["_sms_parts"] == 2
    (event,) = rows(
        db, "SELECT payload FROM core.outbox_event WHERE tenant_id = %s AND event_type = 'core.sms.sent'", tenant_a.id
    )
    assert event["payload"] == {"notification_id": str(sent), "parts": 2, "security": False}


@pytest.mark.inv("INV-NTF-03")
async def test_without_credit_the_message_waits_and_goes_after_a_recharge(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 2)
    ids = [await say(member, f"پیام {n}") for n in range(4)]
    await desk.work()
    assert [row(db, i)["status"] for i in ids] == ["sent", "sent", "held", "held"]
    assert row(db, ids[2])["held_reason"] == "sms_credit_exhausted"
    assert not rows(db, "SELECT 1 FROM core.job WHERE tenant_id = %s AND status IN ('queued','dead')", tenant_a.id)
    (told,) = told_owner(db, tenant_a, "core.sms_credit_exhausted")  # برای دو پیام مانده یک خبر
    assert told["channel"] == "in_app"

    grant_sms_credit(db, tenant_a, 3, version=2)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        assert await SERVICE.release_held(uow) == 1
    await desk.work()
    assert [row(db, i)["status"] for i in ids] == ["sent", "sent", "sent", "held"]
    assert [text for _, _, text in sms.sent] == ["خبر پیام ۰", "خبر پیام ۱", "خبر پیام ۲"]


@pytest.mark.inv("INV-NTF-03")
async def test_a_tenant_without_a_credit_document_pays_nothing(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    sent = await say(member)
    await desk.work()
    assert row(db, sent)["status"] == "held"
    assert sms.sent == []


@pytest.mark.inv("INV-NTF-03")
async def test_a_security_message_needs_no_credit_and_spends_none(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 0)
    urgent, ordinary = await alert(db, member), await say(member)
    await desk.work()
    assert [row(db, i)["status"] for i in (urgent, ordinary)] == ["sent", "held"]
    assert row(db, urgent)["params"]["_sms_parts"] == 1

    grant_sms_credit(db, tenant_a, 1, version=2)  # همان یک بخش: هشدار آن را مصرف نکرده است
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        assert await SERVICE.release_held(uow) == 1
    await desk.work()
    assert row(db, ordinary)["status"] == "sent"
    parts = "SELECT payload FROM core.outbox_event WHERE tenant_id = %s AND event_type = 'core.sms.sent' ORDER BY id"
    assert [e["payload"]["security"] for e in rows(db, parts, tenant_a.id)] == [True, False]


async def test_an_on_premise_customer_has_no_cap(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, app_settings: Settings
) -> None:
    sender = RecordingSms()
    with using_services(serving_with(app_settings, sms=sender)):
        sent = await say(member)
        await desk.work()
    assert row(db, sent)["status"] == "sent"


@pytest.mark.inv("INV-NTF-03")
async def test_parallel_workers_never_pass_the_cap(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, member: Member, sms: RecordingSms
) -> None:
    """شش پیام، سه بخش اعتبار، شش کارگر. رزرو پیش از تماس است، پس دو کارگر همان بخش را خرج نمی‌کنند."""
    grant_sms_credit(db, tenant_a, 3)
    ids = [await say(member, str(n)) for n in range(6)]
    desks = [bench(db, db_router, NOTIFICATION_SEND, worker_id=f"w{n}") for n in range(6)]
    jobs = [job for d in desks for job in await d.claim(1)]
    # هر مستأجر در یک دور یک کار می‌دهد؛ بقیه را همان میزها در دور بعد برمی‌دارند
    await asyncio.gather(*(d.runner.run(job) for d, job in zip(desks, jobs, strict=False)))
    await asyncio.gather(*(d.work() for d in desks))
    states = sorted(row(db, i)["status"] for i in ids)
    assert states == ["held"] * 3 + ["sent"] * 3
    assert len({key for key, _, _ in sms.sent}) == len(sms.sent) == 3


@pytest.mark.inv("INV-NTF-03")
async def test_the_owner_hears_once_at_each_threshold(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 20)
    for n in range(20):
        await say(member, str(n))
    await desk.work()
    notices = told_owner(db, tenant_a, "core.sms_credit_low")
    assert [n["params"] for n in notices] == [
        {"percent": "80", "remaining": "4"},
        {"percent": "95", "remaining": "1"},
    ]
    grant_sms_credit(db, tenant_a, 40, version=2)  # شارژ تازه، هشدار تازه
    for n in range(12):
        await say(member, f"b{n}")
    await desk.work()
    assert len(told_owner(db, tenant_a, "core.sms_credit_low")) == 3


async def test_a_refusal_is_tried_again_with_the_same_key(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 5)
    sms.mood = "refuse"
    sent = await say(member)
    await desk.work()
    waiting = row(db, sent)
    assert (waiting["status"], waiting["attempts"]) == ("pending", 1)
    assert "_sms_parts" not in waiting["params"]  # بخش‌های پیامی که نرفت آزاد است
    assert sms.sent == []
    sms.mood = "ok"
    due(db, tenant_a)
    await desk.work()
    assert row(db, sent)["status"] == "sent"
    assert [key for key, _, _ in sms.sent] == [str(sent)]


async def test_after_eight_refusals_the_owner_hears_once_a_day(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 5)
    sms.mood = "refuse"
    ids = [await say(member, text) for text in ("a", "b")]
    for _ in range(MAX_SENDS + 1):
        await desk.work()
        due(db, tenant_a)
    for sent in ids:
        found = row(db, sent)
        assert (found["status"], found["attempts"], found["last_error"]) == ("failed", MAX_SENDS, {"code": "refused"})
    (told,) = told_owner(db, tenant_a, "core.job_dead")
    assert told["params"] == {"kind": "core.work.sms", "attempts": str(MAX_SENDS)}
    assert "ارسال پیامک" in told["rendered_body"]
    assert (told["resource_type"], told["resource_id"] in ids) == ("core.notification", True)


async def test_a_lost_answer_is_asked_before_anything_is_sent_again(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 5)
    sms.mood = "unknown"  # به گوشی رسیده و پاسخش گم شده است
    sent = await say(member)
    await desk.work()
    assert row(db, sent)["status"] == "sending"
    sms.mood = "ok"
    due(db, tenant_a)
    await desk.work()
    assert row(db, sent)["status"] == "sent"
    assert len(sms.sent) == 1


async def test_a_message_the_provider_does_not_know_is_sent_after_the_question(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 5)
    sms.mood = "lost"
    sent = await say(member)
    await desk.work()
    sms.mood = "ok"
    due(db, tenant_a)
    await desk.work()
    found = row(db, sent)
    assert (found["status"], found["attempts"], len(sms.sent)) == ("sent", 2, 1)


async def test_a_provider_that_cannot_be_asked_ends_as_unknown(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    """دوباره فرستادن شاید دو پیام می‌شد. بخش‌ها هم مصرف‌شده می‌مانند: شاید سرویس‌دهنده پولش را گرفته باشد."""
    grant_sms_credit(db, tenant_a, 5)
    sms.mood, sms.final, sms.lookup = "unknown", True, False
    sent = await say(member)
    await desk.work()
    found = row(db, sent)
    assert (found["status"], found["last_error"]) == ("failed", {"code": "outcome_unknown"})
    assert found["params"]["_sms_parts"] == 1
    due(db, tenant_a)
    await desk.work()
    assert len(sms.sent) == 1


async def test_a_fault_of_the_sender_is_a_result_and_not_a_dead_job(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    """خطایی که قرارداد فرستنده نیست: معلوم نیست پیام رفته یا نه، پس می‌پرسیم؛ پس از هشت بار تکلیف پیام روشن است."""
    grant_sms_credit(db, tenant_a, 5)
    sms.mood = "broken"
    recovers, fails = await say(member, "a"), await say(member, "b")
    await desk.work()
    assert {row(db, i)["status"] for i in (recovers, fails)} == {"sending"}
    sms.mood = "ok"
    expire(db, fails)  # فقط یکی از دو پیام دوباره می‌رود
    due(db, tenant_a)
    await desk.work()
    assert row(db, recovers)["status"] == "sent"
    assert not rows(db, "SELECT 1 FROM core.job WHERE tenant_id = %s AND status = 'dead'", tenant_a.id)
    third = await say(member, "c")
    for _ in range(MAX_SENDS + 1):
        sms.mood = "broken"
        await desk.work()
        due(db, tenant_a)
    found = row(db, third)
    assert (found["status"], found["last_error"]) == ("failed", {"code": "outcome_unknown"})
    assert len(told_owner(db, tenant_a, "core.job_dead")) == 1


async def test_a_message_that_is_too_late_is_never_sent(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    """مهلت میان دو تلاش گذشته است: فقط می‌پرسیم. رفته بود، تمام است؛ نرفته بود، لغو و بخش‌هایش آزاد می‌شود."""
    grant_sms_credit(db, tenant_a, 5)
    sms.mood = "lost"
    never = await say(member, "a")
    await desk.work()
    sms.mood = "unknown"
    arrived = await say(member, "b")
    await desk.work()
    waiting = await say(member, "c")
    assert [row(db, i)["status"] for i in (never, arrived, waiting)] == ["sending", "sending", "pending"]
    for late in (never, arrived, waiting):
        expire(db, late)
    sms.mood = "ok"
    due(db, tenant_a)
    await desk.work()
    assert [row(db, i)["status"] for i in (never, arrived, waiting)] == ["cancelled", "sent", "cancelled"]
    assert [key for key, _, _ in sms.sent] == [str(arrived)]
    assert ["_sms_parts" in row(db, i)["params"] for i in (never, arrived)] == [False, True]


async def test_a_suspended_member_gets_no_message(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    """تعلیق میان نوشتن و فرستادن هم جلو پیام را می‌گیرد."""
    grant_sms_credit(db, tenant_a, 5)
    sms.mood = "lost"
    doubtful = await say(member, "a")
    await desk.work()
    sms.mood = "ok"
    waiting = await say(member, "b")
    suspend(db, member)
    due(db, tenant_a)
    await desk.work()
    assert [row(db, i)["status"] for i in (doubtful, waiting)] == ["cancelled", "cancelled"]
    assert sms.sent == []
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        told = await SERVICE.notify(
            uow,
            category="core.system",
            template_code="core.test_notice",
            params={"text": "c"},
            recipients=[Recipient(user_id=member.user_id)],
        )
    assert told == []


@pytest.mark.inv("INV-JOB-01")
async def test_a_worker_that_died_after_the_call_does_not_send_twice(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, member: Member, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 5)

    class Killed(BaseException):
        pass

    async def crash(*args: object) -> None:
        raise Killed

    sent = await say(member)
    first = bench(db, db_router, NOTIFICATION_SEND, worker_id="first")
    (job,) = await first.claim(1)
    handler: Any = NOTIFICATION_SEND.handler
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(type(handler), "finish", crash)
        with pytest.raises(BaseException, match=r".*") as raised:
            await first.runner.run(job)
        assert isinstance(raised.value, Killed) or raised.group_contains(Killed)
    assert row(db, sent)["status"] == "sending"
    expire_lease(db, job.id)
    second = bench(db, db_router, NOTIFICATION_SEND, worker_id="second")
    assert await second.store.reap() == 1
    due(db, tenant_a)
    await second.work()
    assert row(db, sent)["status"] == "sent"
    assert len(sms.sent) == 1


async def test_a_message_without_a_number_fails_without_retry(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 5)
    sent = await say(member)
    with db.admin() as conn:
        conn.execute("DELETE FROM core.user_login_identifier WHERE user_id = %s", (member.user_id,))
    await desk.work()
    assert row(db, sent)["last_error"] == {"code": "no_address"}
    assert not rows(db, "SELECT 1 FROM core.job WHERE tenant_id = %s AND status = 'queued'", tenant_a.id)


async def test_the_number_is_read_at_the_last_moment_and_stays_nowhere(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 5)
    sent = await say(member)
    with db.admin() as conn:
        conn.execute("DELETE FROM core.user_login_identifier WHERE user_id = %s", (member.user_id,))
    phone = reachable(db, member, prefers=None)  # شماره‌اش پس از ساخته شدن اعلان عوض شد
    await desk.work()
    assert [to for _, to, _ in sms.sent] == [phone]
    assert row(db, sent)["recipient_address"] is None
    for table in ("core.job", "core.outbox_event", "core.audit_log", "core.notification"):
        assert not rows(db, f"SELECT 1 FROM {table} t WHERE t.tenant_id = %s AND strpos(t::text, %s) > 0", tenant_a.id, phone)  # fmt: skip # noqa: E501


@pytest.mark.inv("INV-NTF-03")
def test_the_database_never_holds_a_security_message(db: Database, tenant_a: SeedTenant) -> None:
    with pytest.raises(psycopg.errors.RaiseException, match="HK_NTF_SECURITY_HELD"), db.admin() as conn:
        conn.execute(
            "INSERT INTO core.notification (tenant_id, category, template_code, channel, recipient_user_id, status,"
            " held_reason) VALUES (%s, 'core.security', 'core.new_login', 'sms', %s, 'held', 'sms_credit_exhausted')",
            (tenant_a.id, tenant_a.owner.user_id),
        )


async def test_the_same_news_twice_is_one_message(
    db: Database, tenant_a: SeedTenant, member: Member, desk: Bench, sms: RecordingSms
) -> None:
    grant_sms_credit(db, tenant_a, 50)
    ids = await race(8, lambda _: say(member, dedupe_key="core.test_notice:1"))
    assert len(set(ids)) == 1
    await desk.work()
    assert len(sms.sent) == 1
