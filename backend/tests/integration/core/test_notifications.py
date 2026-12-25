"""اعلان: نوشتن در تراکنش فراخوان، صندوق، ترجیح، قالب و مسیرهای HTTP (INV-NTF-01)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.notifications import (
    SMS_TEMPLATE,
    RecordingSms,
    offer_sms,
    reachable,
    serving_with,
    using_services,
)
from tests.support.runtime import bench, rows
from tests.support.settings import scoped, store
from tests.support.sse import open_stream
from tests.support.tenants import Member, SeedTenant, add_member, ctx_for, open_support_session, set_status

from hesabketab.contracts.events import EventEnvelope
from hesabketab.core.api.notifications import Channel, NotificationService, Recipient, ResourceRef
from hesabketab.core.api.settings import Level, SettingScope
from hesabketab.core.jobs.notifications import NOTIFICATION_CLEANUP, NOTIFICATION_SEND, tell_owners_of_support
from hesabketab.integrations.api.email import FakeEmailSender
from hesabketab.kernel.context import RequestContext, TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import UnitOfWork, unit_of_work
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.money import Money
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import SystemClock

pytestmark = pytest.mark.db
INBOX = "/api/v1/core/notifications"
PREFERENCES = "/api/v1/core/notification-preferences"
TEMPLATES = "/api/v1/core/notification-templates"
APPROVAL = f"{TEMPLATES}/core.approval_needed/in_app/fa-IR"
STREAM = "/api/v1/events/stream?topics=notification"
SELF, MANAGE = "core.notification.self", "core.notification.template.manage"
SERVICE = NotificationService()
Allow = Callable[..., Any]


@pytest.fixture
def services(app_settings: Settings, db_router: DbRouter) -> Iterator[RecordingSms]:
    sender = RecordingSms()
    with using_services(serving_with(app_settings, sms=sender)):
        yield sender


@pytest.fixture
async def edge(app_settings: Settings) -> AsyncIterator[EdgeUnderTest]:
    async with serving(app_settings) as served:
        yield served


async def tell(who: Member, *recipients: Member, **changes: Any) -> list[UUID]:
    notice: dict[str, Any] = {
        "category": "core.approval",
        "template_code": "core.approval_needed",
        "params": {"subject": "فاکتور 12"},
        "recipients": [Recipient(user_id=m.user_id) for m in recipients or (who,)],
    }
    async with unit_of_work(ctx_for(who), TxMode.WRITE) as uow:
        return await SERVICE.notify(uow, **notice | changes)


def audited(db: Database, tenant: SeedTenant, action: str) -> list[dict[str, Any]]:
    sql = "SELECT details::jsonb AS d FROM core.audit_log WHERE tenant_id = %s AND action = %s ORDER BY seq"
    return [row["d"] for row in rows(db, sql, tenant.id, action)]


def stored(db: Database, *ids: UUID) -> list[dict[str, Any]]:
    found = rows(db, "SELECT * FROM core.notification WHERE id = ANY(%s)", list(ids))
    return sorted(found, key=lambda r: ids.index(r["id"]))


# ---------------------------------------------------------------- نوشتن


async def test_a_notice_is_part_of_the_command(db: Database, tenant_a: SeedTenant, services: RecordingSms) -> None:
    """فرمانی که برمی‌گردد نه خبری می‌گذارد و نه کار ارسالی."""
    offer_sms(db)
    reachable(db, tenant_a.owner)
    kept: list[UUID] = []

    async def command() -> None:
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            me = [Recipient(user_id=tenant_a.owner.user_id)]
            kept.extend(
                await SERVICE.notify(
                    uow, category="core.system", template_code=SMS_TEMPLATE, params={"text": "a"}, recipients=me
                )
            )
            raise RuntimeError("rolled back")

    with pytest.raises(RuntimeError, match="rolled back"):
        await command()
    assert len(kept) == 2
    assert stored(db, *kept) == []
    assert not rows(db, "SELECT 1 FROM core.job WHERE tenant_id = %s", tenant_a.id)


async def test_a_notice_keeps_its_text_place_and_language(
    db: Database, tenant_a: SeedTenant, services: RecordingSms
) -> None:
    person = add_member(db, tenant_a, "نفر دوم")
    invoice = ResourceRef("sales.invoice", uuid4())
    ids = await tell(tenant_a.owner, tenant_a.owner, person, resource=invoice)
    for found, member in zip(stored(db, *ids), (tenant_a.owner, person), strict=True):
        assert found["recipient_user_id"] == member.user_id
        assert (found["channel"], found["status"], found["locale"]) == ("in_app", "sent", "fa-IR")
        assert found["rendered_body"].count("فاکتور ۱۲") == 1
        assert (found["resource_type"], found["resource_id"]) == (invoice.type, invoice.id)


async def test_an_amount_is_shown_in_the_unit_of_its_reader(
    db: Database, tenant_a: SeedTenant, services: RecordingSms
) -> None:
    person = add_member(db, tenant_a, "تومانی")
    with scoped(db, tenant_a.id) as conn:
        store(conn, tenant_a.id, "core.amount_display_unit", SettingScope(Level.USER, user_id=person.user_id), "IRT")
    amount = Money(Decimal(2500000), "IRR")
    ids = await tell(tenant_a.owner, tenant_a.owner, person, params={"subject": amount})
    first, second = stored(db, *ids)
    assert "۲٬۵۰۰٬۰۰۰ ریال" in first["rendered_body"]
    assert "۲۵۰٬۰۰۰ تومان" in second["rendered_body"]
    assert first["params"] == second["params"] == {"subject": "2500000 IRR"}


async def test_only_members_of_this_business_are_told(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, services: RecordingSms
) -> None:
    gone = add_member(db, tenant_a, "رفته")
    with db.admin() as conn:
        conn.execute(
            "UPDATE core.tenant_membership SET status = 'removed' WHERE user_id = %s",
            (gone.user_id,),
        )
    assert await tell(tenant_a.owner, tenant_b.owner, gone) == []


async def test_the_same_news_again_returns_the_same_ids(
    db: Database, tenant_a: SeedTenant, services: RecordingSms
) -> None:
    person = add_member(db, tenant_a, "دوم")
    first = await tell(tenant_a.owner, tenant_a.owner, dedupe_key="doc:1")
    both = await tell(tenant_a.owner, tenant_a.owner, person, dedupe_key="doc:1")
    assert both[0] == first[0]
    assert len(set(both)) == 2
    assert await tell(tenant_a.owner, tenant_a.owner, person, dedupe_key="doc:1") == both


async def test_an_outsider_gets_an_sms_or_an_email_by_the_shape_of_the_address(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, app_settings: Settings
) -> None:
    offer_sms(db)
    sms, email = RecordingSms(), FakeEmailSender("test")
    with using_services(serving_with(app_settings, sms=sms, email=email)):
        ids = await tell(
            tenant_a.owner,
            category="core.system",
            template_code=SMS_TEMPLATE,
            params={"text": "سلام"},
            recipients=[Recipient(address="09120000099"), Recipient(address="buyer@shop.example")],
            dedupe_key="outside",
        )
        await bench(db, db_router, NOTIFICATION_SEND).work()
    assert [r["channel"] for r in stored(db, *ids)] == ["sms", "email"]
    assert [r["status"] for r in stored(db, *ids)] == ["sent", "sent"]
    assert [to for _, to, _ in sms.sent if to == "09120000099"] == ["09120000099"]
    assert [m.to for m in email.sent] == ["buyer@shop.example"]
    keys = " ".join(r["dedupe_key"] for r in stored(db, *ids))
    assert "0912" not in keys
    assert "buyer" not in keys


async def test_a_branch_can_turn_text_messages_off(db: Database, tenant_a: SeedTenant, services: RecordingSms) -> None:
    offer_sms(db)
    person = add_member(db, tenant_a, "مشتری شعبه")
    reachable(db, person)
    place = SettingScope(Level.BRANCH, company_id=tenant_a.company_id, branch_id=tenant_a.branch_id)
    with scoped(db, tenant_a.id) as conn:
        store(conn, tenant_a.id, "core.notification.sms_enabled", place, value=False)
    news: dict[str, Any] = {
        "category": "core.system", "template_code": SMS_TEMPLATE, "params": {"text": "a"},
        "company_id": tenant_a.company_id,
    }  # fmt: skip
    everywhere = await tell(tenant_a.owner, person, **news)
    here = await tell(tenant_a.owner, person, branch_id=tenant_a.branch_id, **news)
    assert [r["channel"] for r in stored(db, *everywhere)] == ["in_app", "sms"]
    assert [r["channel"] for r in stored(db, *here)] == ["in_app"]


async def test_email_is_not_offered_when_the_installation_has_none(
    db: Database, tenant_a: SeedTenant, services: RecordingSms
) -> None:
    offer_sms(db)
    person = add_member(db, tenant_a, "ایمیلی")
    reachable(db, person, email=f"{uuid4().hex}@shop.example", prefers="email")
    news = {"category": "core.system", "template_code": SMS_TEMPLATE, "params": {"text": "a"}}
    assert [r["channel"] for r in stored(db, *await tell(tenant_a.owner, person, **news))] == ["in_app"]


async def test_a_template_with_a_secret_has_its_own_sender(uow: UnitOfWork, tenant_a: SeedTenant) -> None:
    me = [Recipient(user_id=tenant_a.owner.user_id)]
    with pytest.raises(ValueError, match="needs a secret"):
        await SERVICE.notify(
            uow, category="core.security", template_code="core.otp", params={"code": "1"}, recipients=me
        )
    with pytest.raises(ValueError, match="belongs to"):
        await SERVICE.notify(uow, category="core.system", template_code="core.new_login", params={}, recipients=me)
    with pytest.raises(ValueError, match="has no variables"):
        await SERVICE.notify(
            uow, category="core.approval", template_code="core.approval_needed", params={"code": "1"}, recipients=me
        )
    with pytest.raises(LookupError):
        await SERVICE.notify(uow, category="core.absent", template_code="core.new_login", params={}, recipients=me)


# ---------------------------------------------------------------- صندوق


async def test_the_inbox_is_the_readers_own(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    members_can({SELF})
    person, other = add_member(db, tenant_a, "یک"), add_member(db, tenant_a, "دو")
    mine = await tell(tenant_a.owner, person)
    theirs = await tell(tenant_a.owner, other)
    foreign = await tell(tenant_b.owner, tenant_b.owner)
    api = await edge.client(person)
    listed = (await api.get(INBOX)).json()
    assert [row["id"] for row in listed["data"]] == [str(i) for i in mine]
    assert "فاکتور ۱۲" in listed["data"][0]["body"]
    marked = await api.post(f"{INBOX}/read", json={"ids": [str(i) for i in (*mine, *theirs, *foreign)]})
    assert (marked.status_code, marked.json()) == (200, {"marked": 1})
    assert (await api.post(f"{INBOX}/read", json={"all": True})).json() == {"marked": 0}
    assert audited(db, tenant_a, "core.notification.read") == [{"count": 1}]  # خواندنِ دوباره کاری نکرده است
    assert [r["read_at"] is None for r in stored(db, *mine, *theirs, *foreign)] == [False, True, True]
    unread = await api.get(INBOX, params={"read_at__isnull": "true"})
    assert unread.json()["data"] == []


async def test_the_inbox_pages_newest_first(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    members_can({SELF})
    person = add_member(db, tenant_a, "پرخبر")
    ids = [str((await tell(tenant_a.owner, person))[0]) for _ in range(5)]
    api = await edge.client(person)
    seen: list[str] = []
    params: dict[str, str] = {"limit": "2"}
    while True:
        page = (await api.get(INBOX, params=params)).json()
        seen += [row["id"] for row in page["data"]]
        if not page["page"]["next_cursor"]:
            break
        params["cursor"] = page["page"]["next_cursor"]
    assert seen == ids[::-1]


@pytest.mark.parametrize("body", [{}, {"all": True, "ids": [str(uuid4())]}, {"ids": ["x"]}, {"ids": [], "all": False}])
async def test_marking_needs_one_clear_choice(
    body: dict[str, Any], tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    api = await edge.client(tenant_a.owner)
    assert (await api.post(f"{INBOX}/read", json=body)).status_code == 422


async def test_no_right_no_inbox(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow, worker: Member
) -> None:
    members_can(set())
    api = await edge.client(worker)
    calls = [
        api.get(INBOX),
        api.post(f"{INBOX}/read", json={"all": True}),
        api.get(PREFERENCES),
        api.put(PREFERENCES, json={"data": [{"category": "core.system", "channel": "sms", "enabled": True}]}),
        api.get(TEMPLATES),
        api.get(APPROVAL),
        api.put(APPROVAL, json={"body": "x"}, headers={"If-None-Match": "*"}),
        api.delete(APPROVAL, headers={"If-Match": '"1"'}),
    ]
    assert {(await call).status_code for call in calls} == {403}


async def test_a_notice_reaches_the_open_page_of_its_reader_only(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    members_can({SELF})
    person, other = add_member(db, tenant_a, "باز"), add_member(db, tenant_a, "دیگر")
    first, second = await edge.client(person), await edge.client(other)
    async with open_stream(edge.app, first, STREAM) as mine, open_stream(edge.app, second, STREAM) as theirs:
        for stream in (mine, theirs):
            assert (await stream.next() or {})["event"] == "ready"
        await tell(tenant_a.owner, person)
        heard = await mine.next()
        assert heard is not None
        assert heard["data"] == {"topic": "notification", "key": str(person.user_id), "version": None}
        assert await theirs.silent()


# ---------------------------------------------------------------- خبر پشتیبانی


async def test_the_support_notice_of_the_database_is_readable(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    """ردیف را تریگر می‌نویسد و متن ندارد؛ در مستأجر فقط‌خواندنی هم همان لحظه دیده می‌شود."""
    session = open_support_session(db, tenant_a, "read_only")
    set_status(db, tenant_a, TenantStatus.READ_ONLY)
    api = await edge.client(tenant_a.owner)
    (notice,) = [r for r in (await api.get(INBOX)).json()["data"] if r["resource_id"] == str(session.session_id)]
    assert notice["title"] == "دسترسی پشتیبانی"
    assert "پشتیبان پشتیبان به دلیل «بررسی خطای گزارش تراز»" in notice["body"]
    assert "{" not in notice["body"]


@pytest.mark.parametrize("mode", ["read_only", "read_write"])
async def test_support_cannot_hide_a_notice_from_the_owner(
    mode: str, db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    """خبر «پشتیبانی وارد شد» در صندوق همان مالکی است که پشتیبان به‌جای او نشسته است؛ نه خوانده‌شده‌اش می‌کند و نه
    کانال‌هایش را عوض می‌کند."""
    session = open_support_session(db, tenant_a, mode, target=tenant_a.owner.user_id)
    support = await edge.client(tenant_a.owner, impersonation=session)
    assert (await support.get(INBOX)).status_code == (200 if mode == "read_write" else 403)
    quiet = {"data": [{"category": "core.approval", "channel": "in_app", "enabled": False}]}
    assert (await support.post(f"{INBOX}/read", json={"all": True})).status_code == 403
    assert (await support.put(PREFERENCES, json=quiet)).status_code == 403
    owner = await edge.client(tenant_a.owner)
    unread = (await owner.get(INBOX, params={"read_at__isnull": "true"})).json()["data"]
    assert str(session.session_id) in {row["resource_id"] for row in unread}
    assert not rows(db, "SELECT 1 FROM core.notification_preference WHERE tenant_id = %s", tenant_a.id)


async def test_the_support_subscriber_adds_nothing_twice(
    db: Database, tenant_a: SeedTenant, db_router: DbRouter, services: RecordingSms
) -> None:
    session = open_support_session(db, tenant_a, "read_only")
    event = EventEnvelope(
        id=uuid7(), type="core.impersonation.started", version=1, tenant_id=tenant_a.id, company_id=None,
        aggregate_type="core.impersonation_session", aggregate_id=session.session_id, occurred_at=SystemClock().now(),
        actor_user_id=None, request_id=None, payload={},
    )  # fmt: skip
    for _ in range(2):
        async with unit_of_work(RequestContext.system(tenant_a.ref, request_id="r"), TxMode.WRITE) as uow:
            await tell_owners_of_support(uow, event)
    sql = "SELECT dedupe_key, channel FROM core.notification WHERE strpos(dedupe_key, %s) > 0 ORDER BY channel"
    key = f"core.impersonation_start:{session.session_id}:{tenant_a.owner.user_id}"
    found = [(r["channel"], r["dedupe_key"]) for r in rows(db, sql, str(session.session_id))]
    assert found == [("in_app", key), ("sms", f"{key}:sms")]


# ---------------------------------------------------------------- ترجیح


@pytest.mark.inv("INV-NTF-01")
async def test_a_mandatory_category_cannot_be_turned_off(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    api = await edge.client(tenant_a.owner)
    listed = {(r["category"], r["channel"]): r for r in (await api.get(PREFERENCES)).json()["data"]}
    assert listed["core.security", "sms"]["mandatory"]
    assert not listed["core.approval", "in_app"]["mandatory"]
    for category in ("core.security", "core.support", "core.billing"):
        for channel in Channel:  # خاموش کردن پیش‌فرض، و روشن کردن کانالی که دیگر خاموش نمی‌شد
            row = listed[category, channel.value]
            assert row["mandatory"]
            body = {"data": [{"category": category, "channel": channel.value, "enabled": not row["enabled"]}]}
            refused = await api.put(PREFERENCES, json=body)
            assert (refused.status_code, refused.json()["code"]) == (409, "core.notification.category_mandatory")
    with pytest.raises(psycopg.errors.RaiseException, match="HK_NTF_MANDATORY"), db.admin() as conn:
        conn.execute(
            "INSERT INTO core.notification_preference (tenant_id, user_id, category, channel, enabled)"
            " VALUES (%s, %s, 'core.security', 'sms', false)",
            (tenant_a.id, tenant_a.owner.user_id),
        )


async def test_sending_the_list_back_changes_nothing(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    api = await edge.client(tenant_a.owner)
    listed = (await api.get(PREFERENCES)).json()
    same = {"data": [{k: row[k] for k in ("category", "channel", "enabled")} for row in listed["data"]]}
    saved = await api.put(PREFERENCES, json=same)
    assert (saved.status_code, saved.json()) == (200, listed)
    assert not rows(db, "SELECT 1 FROM core.notification_preference WHERE tenant_id = %s", tenant_a.id)
    assert audited(db, tenant_a, "core.notification.preference.changed") == []


async def test_a_choice_changes_the_next_notice_and_nobody_elses(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    members_can({SELF})
    person, other = add_member(db, tenant_a, "ساکت"), add_member(db, tenant_a, "عادی")
    api = await edge.client(person)
    quiet = {"data": [{"category": "core.approval", "channel": "in_app", "enabled": False}]}
    first = await api.put(PREFERENCES, json=quiet)
    assert first.status_code == 200
    assert (await api.put(PREFERENCES, json=quiet)).json() == first.json()
    changed = audited(db, tenant_a, "core.notification.preference.changed")
    assert changed == [{"core.approval:in_app": [True, False]}]
    ids = await tell(tenant_a.owner, person, other)
    assert [r["recipient_user_id"] for r in stored(db, *ids)] == [other.user_id]


async def test_an_unknown_category_is_a_field_error(
    tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    api = await edge.client(tenant_a.owner)
    body = {"data": [{"category": "core.absent", "channel": "sms", "enabled": True}]}
    refused = await api.put(PREFERENCES, json=body)
    assert refused.status_code == 422
    assert refused.json()["errors"][0]["pointer"] == "/data/0/category"


# ---------------------------------------------------------------- قالب


async def test_a_business_writes_its_own_text(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, edge: EdgeUnderTest, members_can: Allow, worker: Member
) -> None:
    members_can({MANAGE})
    api = await edge.client(worker)
    before = (await api.get(APPROVAL)).json()
    assert (before["body"], before["row_version"], before["overridable"]) == (None, None, True)
    text = {"subject": "کار تازه", "body": "لطفاً {subject} را ببینید", "is_active": True}
    created = await api.put(APPROVAL, json=text, headers={"If-None-Match": "*"})
    assert created.status_code == 200, created.text
    assert created.json()["row_version"] == 1
    again = await api.put(APPROVAL, json=text, headers={"If-None-Match": "*"})
    assert (again.status_code, again.json()["code"]) == (412, "core.concurrency.stale")
    (mine,) = stored(db, *await tell(tenant_a.owner, tenant_a.owner))
    (theirs,) = stored(db, *await tell(tenant_b.owner, tenant_b.owner))
    assert (mine["rendered_subject"], mine["rendered_body"]) == ("کار تازه", "لطفاً فاکتور ۱۲ را ببینید")
    assert theirs["rendered_subject"] != "کار تازه"

    off = await api.put(APPROVAL, json=text | {"is_active": False}, headers={"If-Match": '"1"'})
    assert off.json()["row_version"] == 2
    (default,) = stored(db, *await tell(tenant_a.owner, tenant_a.owner))
    assert default["rendered_subject"] == theirs["rendered_subject"]
    assert (await api.delete(APPROVAL, headers={"If-Match": '"1"'})).status_code == 412
    assert (await api.delete(APPROVAL, headers={"If-Match": '"2"'})).status_code == 204
    assert (await api.delete(APPROVAL, headers={"If-Match": '"2"'})).status_code == 404
    first, second, third = audited(db, tenant_a, MANAGE)
    assert (first["before"], first["after"]) == (None, text)
    assert (second["before"], second["after"]) == (text, text | {"is_active": False})
    assert (third["before"], third["after"]) == (text | {"is_active": False}, None)


@pytest.mark.parametrize("text", ["{code}", "{subject", "{{subject}}", "{subject.x}"])
async def test_a_text_with_an_unknown_variable_is_refused(
    text: str, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    api = await edge.client(tenant_a.owner)
    refused = await api.put(APPROVAL, json={"body": text}, headers={"If-None-Match": "*"})
    assert refused.status_code == 422
    (error,) = refused.json()["errors"]
    assert (error["pointer"], error["code"]) == ("/body", "core.notification.template_variable")


@pytest.mark.parametrize("field", ["subject", "body"])
@pytest.mark.parametrize("text", ["   ", "\N{ZERO WIDTH NON-JOINER}\N{ZERO WIDTH SPACE}", "\N{RIGHT-TO-LEFT MARK} "])
async def test_a_text_nobody_can_see_is_refused(
    text: str, field: str, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    api = await edge.client(tenant_a.owner)
    body = {"body": "x", field: text}
    assert (await api.put(APPROVAL, json=body, headers={"If-None-Match": "*"})).status_code == 422


@pytest.mark.parametrize("path", ["core.otp/sms", "core.new_login/in_app", "core.impersonation_start/in_app"])
async def test_a_security_text_is_fixed(
    path: str, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    api = await edge.client(tenant_a.owner)
    refused = await api.put(f"{TEMPLATES}/{path}/fa-IR", json={"body": "x"}, headers={"If-None-Match": "*"})
    assert (refused.status_code, refused.json()["code"]) == (409, "core.notification.template_fixed")


@pytest.mark.fresh_db  # کاتالوگ قالب‌ها مشترک است و آزمون‌های دیگر به آن می‌افزایند
async def test_template_list_filters_and_missing_ones(
    tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    api = await edge.client(tenant_a.owner)
    listed = await api.get(TEMPLATES, params={"channel": "sms", "category": "core.security"})
    assert [row["code"] for row in listed.json()["data"]] == ["core.otp"]
    assert (await api.get(f"{TEMPLATES}/core.absent/sms/fa-IR")).status_code == 404
    assert (await api.get(f"{TEMPLATES}/core.otp/email/fa-IR")).status_code == 404
    assert (await api.put(APPROVAL, json={"body": "{subject}"})).status_code == 428


# ---------------------------------------------------------------- پاک‌سازی


async def test_the_daily_job_cancels_what_is_too_late(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, app_settings: Settings
) -> None:
    offer_sms(db)
    person = add_member(db, tenant_a, "دیر")
    reachable(db, person)
    news = {
        "category": "core.system",
        "template_code": SMS_TEMPLATE,
        "params": {"text": "a"},
        "channels": {Channel.SMS},
    }
    with using_services(serving_with(app_settings, sms=RecordingSms(), prepaid=True)):
        late = await tell(tenant_a.owner, person, expires_in=timedelta(hours=1), **news)
        kept = await tell(tenant_a.owner, person, **news)
        desk = bench(db, db_router, NOTIFICATION_SEND, NOTIFICATION_CLEANUP)
        await desk.work()
        assert [r["status"] for r in stored(db, *late, *kept)] == ["held", "held"]
        with db.admin() as conn:
            conn.execute("UPDATE core.notification SET expires_at = now() - interval '1 s' WHERE id = %s", (late[0],))
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            await desk.queue.enqueue(uow, NOTIFICATION_CLEANUP, NOTIFICATION_CLEANUP.payload_model())
        await desk.work()
    assert [r["status"] for r in stored(db, *late, *kept)] == ["cancelled", "held"]


async def test_the_daily_job_ends_a_message_whose_process_died(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, services: RecordingSms
) -> None:
    """هیچ کاری دیگر سراغ این ردیف‌ها نمی‌آید: پیامک دعوتی که فرایندش پیش از ثبت نتیجه کشته شد."""
    with db.admin() as conn:
        conn.execute("SET session_replication_role = replica")  # updated_at را تریگر می‌نویسد
        for age in ("2 days", "1 hour"):
            conn.execute(
                "INSERT INTO core.notification (tenant_id, category, template_code, channel, recipient_user_id, status,"
                " params, dedupe_key, updated_at) VALUES (%s, 'core.system', 'core.invitation', 'sms', %s, 'sending',"
                " '{\"_sms_parts\": 3}', %s, now() - %s::interval)",
                (tenant_a.id, tenant_a.owner.user_id, age, age),
            )
    desk = bench(db, db_router, NOTIFICATION_CLEANUP)
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        await desk.queue.enqueue(uow, NOTIFICATION_CLEANUP, NOTIFICATION_CLEANUP.payload_model())
    await desk.work()
    sql = "SELECT dedupe_key, status, last_error, params FROM core.notification WHERE tenant_id = %s ORDER BY 1 DESC"
    old, new = rows(db, sql, tenant_a.id)
    assert (old["status"], old["last_error"], old["params"]) == (
        "failed",
        {"code": "outcome_unknown"},
        {"_sms_parts": 3},  # شاید رفته و پولش گرفته شده باشد
    )
    assert new["status"] == "sending"


async def test_a_repeated_command_is_one_command(
    db: Database, tenant_a: SeedTenant, edge: EdgeUnderTest, members_can: Allow
) -> None:
    """پاسخ گم‌شده و همان درخواست دوباره: نه خطای نسخه و نه ردیف ممیزی دوم."""
    api = await edge.client(tenant_a.owner)
    await tell(tenant_a.owner, tenant_a.owner)
    quiet = {"data": [{"category": "core.approval", "channel": "in_app", "enabled": False}]}
    commands: list[tuple[str, str, dict[str, Any], str, int]] = [
        ("POST", f"{INBOX}/read", {"json": {"all": True}}, "core.notification.read", 1),
        ("PUT", PREFERENCES, {"json": quiet}, "core.notification.preference.changed", 1),
        ("PUT", APPROVAL, {"json": {"body": "x"}, "headers": {"If-None-Match": "*"}}, MANAGE, 1),
        ("DELETE", APPROVAL, {"headers": {"If-Match": '"1"'}}, MANAGE, 2),
    ]
    for method, path, options, action, written in commands:
        headers = options.pop("headers", {}) | {"Idempotency-Key": uuid4().hex}
        first, again = [await api.request(method, path, headers=headers, **options) for _ in range(2)]
        assert first.status_code in {200, 204}, first.text
        assert again.status_code == first.status_code, path
        assert not first.content or again.json() == first.json(), path
        assert again.headers["Idempotent-Replayed"] == "true", path
        assert len(audited(db, tenant_a, action)) == written, path
