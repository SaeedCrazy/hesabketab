"""درخواست دادهٔ شخصی: ثبت، تأیید شخص دیگر، حذف یا نسخه‌برداری، و آنچه به حکم قانون می‌ماند (INV-RET-03)."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from tests.support.authz import StandingRole
from tests.support.clock import FrozenClock
from tests.support.database import Database
from tests.support.http import EdgeUnderTest, serving
from tests.support.notifications import offer_sms, reachable
from tests.support.runtime import rows
from tests.support.tenants import Member, SeedTenant, add_member, ctx_for, just_now, open_support_session

from hesabketab.core.api.retention import DataSubjectService
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-RET-03")]
REQUESTS, HOLDS = "/api/v1/core/data-subject-requests", "/api/v1/core/legal-holds"


@dataclass
class Office:
    """کسب‌وکاری با مالک، مسئول دادهٔ شخصی و کارمندی که رفته است."""

    db: Database
    edge: EdgeUnderTest
    tenant: SeedTenant
    officer: Member
    person: Member
    mobile: str
    owner: httpx.AsyncClient
    second: httpx.AsyncClient

    async def ask(self, kind: str = "erase", person: Member | None = None, **more: Any) -> str:
        body = {"subject_type": "user", "subject_id": str((person or self.person).user_id), "request_type": kind}
        made = await self.owner.post(REQUESTS, json=body | more, headers=key())
        assert made.status_code == 201, made.text
        assert (made.json()["status"], made.json()["plan"]) == ("received", [])
        return f"{REQUESTS}/{made.json()['id']}"

    async def approved(self, kind: str = "erase", person: Member | None = None) -> str:
        path = await self.ask(kind, person)
        answer = await self.second.post(f"{path}/approve", json={"note": "بررسی شد"})
        assert (answer.status_code, answer.json()["status"]) == (200, "approved"), answer.text
        return path

    async def done(self, path: str) -> dict[str, Any]:
        answer = await self.owner.post(f"{path}/execute", json={}, headers=key())
        assert (answer.status_code, answer.json()["status"]) == (200, "completed"), answer.text
        body: dict[str, Any] = answer.json()
        return body

    def remove(self, person: Member) -> None:
        with self.db.admin() as conn:
            conn.execute("SET LOCAL session_replication_role = replica")
            conn.execute(
                "UPDATE core.tenant_membership SET status = 'removed', title = 'حسابدار' WHERE user_id = %s",
                (person.user_id,),
            )


def key() -> dict[str, str]:
    return {"Idempotency-Key": uuid4().hex}


def notice(db: Database, tenant: SeedTenant, person: Member, status: str = "sent") -> None:
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "INSERT INTO core.notification (id, tenant_id, recipient_user_id, category, channel, template_code, locale,"
            " recipient_address, rendered_body, params, status) VALUES (%s, %s, %s, 'core.system', 'sms', %s, 'fa-IR',"
            " '09121112233', 'زهرا، حقوق شما واریز شد', %s, %s)",
            (uuid7(), tenant.id, person.user_id, offer_sms(db), '{"text": "زهرا", "_sms_parts": 2}', status),
        )


@pytest.fixture
async def office(
    app_settings: Settings, db: Database, db_router: DbRouter, tenant_a: SeedTenant, members_can: StandingRole
) -> AsyncIterator[Office]:
    members_can({"core.data_request.manage"})
    officer, person = add_member(db, tenant_a, "مسئول داده"), add_member(db, tenant_a, "زهرا")
    mobile = reachable(db, person)
    async with serving(app_settings) as edge:
        yield Office(
            db, edge, tenant_a, officer, person, mobile, await edge.client(tenant_a.owner), await edge.client(officer)
        )


def places(result: dict[str, Any], part: str) -> dict[str, str | None]:
    return {place["table"]: place["reason"] for place in result[part]}


# ---------------------------------------------------------------- حذف


async def test_erasing_a_former_member_keeps_only_what_the_law_wants(office: Office) -> None:
    db, person = office.db, office.person
    notice(db, office.tenant, person)
    notice(db, office.tenant, office.tenant.owner)
    office.remove(person)
    path = await office.approved()
    plan = {place["table"]: place["action"] for place in (await office.owner.get(path)).json()["plan"]}
    assert (plan["core.tenant_membership"], plan["core.notification"]) == ("erase", "erase")
    # حساب ورود مال خود اوست؛ پس از رفتن حتی دیده هم نمی‌شود و شاید در کسب‌وکار دیگری کار کند
    assert not {"core.app_user", "core.user_login_identifier"} & plan.keys()
    result = (await office.done(path))["result"]
    assert places(result, "erased") == {"core.tenant_membership": None, "core.notification": None}
    assert places(result, "kept") == {"core.notification_preference": "not_personal"}

    [mine] = rows(
        db,
        "SELECT recipient_address, rendered_subject, rendered_body, params FROM core.notification"
        " WHERE recipient_user_id = %s",
        person.user_id,
    )
    # شمار بخش‌های پیامک مصرف اعتبار کسب‌وکار است و می‌ماند
    assert mine == {
        "recipient_address": None, "rendered_subject": None, "rendered_body": None, "params": {"_sms_parts": 2},
    }  # fmt: skip
    [others] = rows(
        db, "SELECT rendered_body FROM core.notification WHERE recipient_user_id = %s", office.tenant.owner.user_id
    )
    assert "واریز" in others["rendered_body"]
    assert rows(db, "SELECT title FROM core.tenant_membership WHERE user_id = %s", person.user_id) == [{"title": None}]
    [login] = rows(db, "SELECT value FROM core.user_login_identifier WHERE user_id = %s", person.user_id)
    assert login["value"] == office.mobile
    trail = rows(
        db,
        "SELECT action, details::text AS d FROM core.audit_log WHERE action LIKE 'core.data_request.%%' ORDER BY seq",
    )
    assert [t["action"].rpartition(".")[2] for t in trail] == ["received", "approved", "completed"]
    traces = json.dumps([*trail, result], ensure_ascii=False, default=str)
    assert "زهرا" not in traces
    assert office.mobile not in traces


async def test_the_data_of_an_active_member_stays_until_he_leaves(office: Office) -> None:
    notice(office.db, office.tenant, office.person)
    result = (await office.done(await office.approved()))["result"]
    assert result["erased"] == []
    assert places(result, "kept")["core.tenant_membership"] == "active_member"
    assert places(result, "kept")["core.user_login_identifier"] == "own_account"


async def test_what_changed_after_the_approval_is_judged_again(office: Office) -> None:
    """برنامه هنگام تأیید «ماندنی» بود؛ عضو که پس از آن رفت، چیزی بیش از آنچه تأیید شده پاک نمی‌شود."""
    notice(office.db, office.tenant, office.person)
    path = await office.approved()
    office.remove(office.person)
    result = (await office.done(path))["result"]
    assert result["erased"] == []
    assert places(result, "kept")["core.notification"] == "not_approved"


async def test_a_message_on_its_way_is_left_alone(office: Office) -> None:
    notice(office.db, office.tenant, office.person)
    notice(office.db, office.tenant, office.person, "pending")
    office.remove(office.person)
    result = (await office.done(await office.approved()))["result"]
    counts = {
        part: next(p["rows"] for p in result[part] if p["table"] == "core.notification") for part in ("erased", "kept")
    }
    assert counts == {"erased": 1, "kept": 1}
    assert places(result, "kept")["core.notification"] == "in_use"


@pytest.mark.inv("INV-RET-02")
@pytest.mark.parametrize("scope", ["subject", "tenant", "company"])
async def test_a_hold_placed_after_the_approval_still_stops_it(office: Office, scope: str) -> None:
    office.remove(office.person)
    path = await office.approved()
    target = {
        "subject": {"subject_type": "user", "subject_id": str(office.person.user_id)},
        "company": {"company_id": str(office.tenant.company_id)},
        "tenant": {},
    }[scope]
    hold = await office.owner.post(HOLDS, json={"scope": scope, "reason": "دستور دادگاه"} | target, headers=key())
    assert hold.status_code == 201, hold.text
    refused = await office.owner.post(f"{path}/execute", json={}, headers=key())
    assert (refused.status_code, refused.json()["code"]) == (409, "core.legal_hold.active")
    assert (await office.owner.get(path)).json()["status"] == "approved"
    assert (await office.owner.post(f"{HOLDS}/{hold.json()['id']}/release")).status_code == 200
    await office.done(path)


# ---------------------------------------------------------------- چرخه


async def test_who_enters_a_request_does_not_approve_it(office: Office) -> None:
    path = await office.ask()
    own = await office.owner.post(f"{path}/approve", json={})
    assert (own.status_code, own.json()["code"]) == (403, "core.data_request.own_decision")
    early = await office.owner.post(f"{path}/execute", json={}, headers=key())
    assert (early.status_code, early.json()["code"]) == (409, "core.data_request.state_invalid")
    assert (await office.second.post(f"{path}/approve", json={})).status_code == 200
    assert (await office.second.post(f"{path}/approve", json={})).status_code == 409
    taken = (await office.owner.get(path)).json()
    assert (taken["requested_by"], taken["approved_by"]) == (
        str(office.tenant.owner.user_id), str(office.officer.user_id),
    )  # fmt: skip


async def test_a_rejection_is_final_and_the_requester_may_withdraw(office: Office) -> None:
    path = await office.ask()
    answer = await office.owner.post(f"{path}/reject", json={"note": "اشتباه ثبت شد"})
    assert (answer.status_code, answer.json()["status"]) == (200, "rejected"), answer.text
    for step in ("approve", "reject"):
        assert (await office.second.post(f"{path}/{step}", json={})).status_code == 409
    assert (await office.owner.post(f"{path}/execute", json={}, headers=key())).status_code == 409


async def test_a_repeated_command_erases_once(office: Office) -> None:
    notice(office.db, office.tenant, office.person)
    office.remove(office.person)
    path, same = await office.approved(), key()
    first = await office.owner.post(f"{path}/execute", json={}, headers=same)
    second = await office.owner.post(f"{path}/execute", json={}, headers=same)
    assert (first.status_code, second.status_code) == (200, 200), second.text
    assert first.json() == second.json()
    assert (await office.owner.post(f"{path}/execute", json={}, headers=key())).status_code == 409
    assert (await office.owner.post(f"{path}/execute", json={})).status_code == 428
    events = rows(office.db, "SELECT payload FROM core.outbox_event WHERE event_type = 'core.data_request.completed'")
    assert len(events) == 1


async def test_only_a_known_person_can_be_asked_about(office: Office, tenant_b: SeedTenant) -> None:
    for kind, person, code in (
        ("user", uuid4(), "core.reference.not_found"),
        ("user", tenant_b.owner.user_id, "core.reference.not_found"),  # آدم‌های کسب‌وکار دیگر این‌جا ناشناس‌اند
        ("employee", uuid4(), "core.data_request.subject_unsupported"),  # تا ماژول حقوق نیاید
    ):
        body = {"subject_type": kind, "subject_id": str(person), "request_type": "access"}
        answer = await office.owner.post(REQUESTS, json=body, headers=key())
        assert (answer.status_code, answer.json()["code"]) == (422, code)
    body = {"subject_type": "user", "subject_id": str(office.person.user_id), "request_type": "access"}
    forged = await office.owner.post(REQUESTS, json=body | {"requested_via": "platform_support"}, headers=key())
    assert forged.status_code == 422
    assert rows(office.db, "SELECT 1 FROM core.data_subject_request") == []


async def test_requests_stay_inside_their_business_and_their_right(
    office: Office, tenant_b: SeedTenant, members_can: StandingRole
) -> None:
    path = await office.ask("access")
    neighbour = await office.edge.client(tenant_b.owner)
    assert (await neighbour.get(REQUESTS)).json()["data"] == []
    for answer in (
        await neighbour.get(path),
        await neighbour.post(f"{path}/approve", json={}),
        await neighbour.post(f"{path}/data"),
    ):
        assert answer.status_code == 404, answer.text
    members_can({"core.member.read"})
    clerk = await office.edge.client(office.person)
    assert (await clerk.get(REQUESTS)).status_code == 403
    stale = await office.edge.client(office.tenant.owner, mfa_at=just_now() - timedelta(hours=2))
    assert (await stale.post(f"{path}/reject", json={})).status_code == 401
    open_ones = await office.owner.get(REQUESTS, params={"status": "received", "request_type": "access"})
    assert [r["id"] for r in open_ones.json()["data"]] == [path.rpartition("/")[2]]


async def test_a_support_person_has_nothing_to_do_here(office: Office) -> None:
    session = open_support_session(office.db, office.tenant, "read_write", target=office.tenant.owner.user_id)
    helper = await office.edge.client(office.tenant.owner, impersonation=session)
    body = {"subject_type": "user", "subject_id": str(office.person.user_id), "request_type": "export"}
    answer = await helper.post(REQUESTS, json=body, headers=key())
    assert answer.status_code == 403, answer.text


async def test_the_history_of_a_personal_setting_is_shown_as_kept(office: Office, members_can: StandingRole) -> None:
    """مقدار تنظیم شخصی حذف می‌شود ولی تاریخچهٔ آن فقط‌افزودنی است؛ پاسخ درخواست باید همین را بگوید."""
    members_can({"core.data_request.manage", "core.setting.self"})
    mine = await office.edge.client(office.person)
    path = "/api/v1/me/settings/core.locale"
    assert (await mine.put(path, json={"value": "en-US"}, headers={"If-None-Match": "*"})).status_code == 200
    office.remove(office.person)
    result = (await office.done(await office.approved()))["result"]
    assert places(result, "erased")["core.setting_value"] is None
    assert places(result, "kept")["core.setting_history"] == "legal_record"
    left = rows(office.db, "SELECT op FROM core.setting_history WHERE user_id = %s", office.person.user_id)
    assert [row["op"] for row in left] == ["insert", "delete"]
    request = await office.approved("access")
    await office.done(request)
    parts = {p["table"]: p["rows"] for p in (await office.owner.post(f"{request}/data")).json()["parts"]}
    assert [row["old_value"] or row["new_value"] for row in parts["core.setting_history"]] == ["en-US", "en-US"]


# ---------------------------------------------------------------- نسخهٔ داده


async def test_a_copy_has_the_data_of_one_person_and_leaves_a_trace(office: Office) -> None:
    notice(office.db, office.tenant, office.person)
    notice(office.db, office.tenant, office.tenant.owner)
    path = await office.approved("export")
    assert (await office.owner.post(f"{path}/data")).status_code == 409  # پیش از اجرا
    summary = await office.done(path)
    assert summary["result"]["located"] >= 3
    copy = await office.owner.post(f"{path}/data")
    assert copy.status_code == 200, copy.text
    parts = {part["table"]: part for part in copy.json()["parts"]}
    assert parts["core.app_user"]["rows"][0]["display_name"] == "کاربر زهرا"
    assert parts["core.user_login_identifier"]["rows"][0]["value"] == office.mobile
    [message] = parts["core.notification"]["rows"]
    assert message["rendered_body"] == "زهرا، حقوق شما واریز شد"
    assert not any(
        "password" in name or "hash" in name or "secret" in name
        for p in parts.values()
        for r in p["rows"]
        for name in r
    )
    reads = rows(office.db, "SELECT actor_user_id FROM core.audit_log WHERE action = 'core.data_request.read'")
    assert [r["actor_user_id"] for r in reads] == [office.tenant.owner.user_id]
    # خلاصهٔ ذخیره‌شده و کلید تکرار هیچ دادهٔ شخصی ندارد
    kept = rows(office.db, "SELECT plan, result FROM core.data_subject_request")
    assert "واریز" not in json.dumps(kept, ensure_ascii=False)
    assert "واریز" not in str(rows(office.db, "SELECT * FROM core.idempotency_key"))


async def test_a_copy_is_available_for_thirty_days(office: Office) -> None:
    path = await office.approved("access")
    await office.done(path)
    request = path.rpartition("/")[2]
    for days, allowed in ((29, True), (31, False)):
        later = DataSubjectService(clock=FrozenClock(just_now() + timedelta(days=days)))
        async with unit_of_work(ctx_for(office.tenant.owner), TxMode.WRITE) as uow:
            if allowed:
                assert (await later.read(uow, UUID(request))).parts
            else:
                with pytest.raises(ProblemError) as error:
                    await later.read(uow, UUID(request))
                assert error.value.code is ErrorCode.DATA_REQUEST_STATE_INVALID


async def test_a_correction_is_only_noted(office: Office) -> None:
    path = await office.approved("rectify")
    done = await office.owner.post(f"{path}/execute", json={"note": "شمارهٔ تماس اصلاح شد"}, headers=key())
    assert done.json()["result"] == {"note": "شمارهٔ تماس اصلاح شد"}
    assert (await office.owner.post(f"{path}/data")).status_code == 409
