"""رضایت پشتیبانی و جلسهٔ آن: پنجرهٔ رضایت، تأییدکنندهٔ دوم، ادعای یک‌بارمصرف و لغو فوری (INV-IMP-01 تا 04)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.http import serving
from tests.support.runtime import rows
from tests.support.support_access import GRANTS, SESSIONS, Credentials, SupportDesk, support_desk
from tests.support.tenancy import ControlDesk, MemoryKeyrings
from tests.support.tenants import SeedTenant, add_member, ctx_for

from hesabketab.contracts.control.v1 import SupportPolicy
from hesabketab.contracts.events import EventEnvelope
from hesabketab.core.api.support import SupportAccessService
from hesabketab.core.api.tenancy_state import DesiredStateApplier
from hesabketab.core.infra.support_assertion import SupportAssertions
from hesabketab.core.jobs.support import ExpireIn, expire_session, watch_expiry
from hesabketab.kernel.context import RequestContext, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.jobs.spec import JobContext
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import SystemClock

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router")]
PAGE = "/api/v1/core/settings"  # صفحه‌ای که نقش `support_readonly` می‌بیند


@pytest.fixture
async def desk(app_settings: Settings, db_router: DbRouter) -> AsyncIterator[SupportDesk]:
    async with support_desk(app_settings) as running:
        yield running


def events(db: Database, tenant: SeedTenant, *types: str) -> list[tuple[str, dict[str, Any]]]:
    sql = "SELECT event_type, payload FROM core.outbox_event WHERE tenant_id = %s AND event_type = ANY(%s) ORDER BY id"
    return [(r["event_type"], r["payload"]) for r in rows(db, sql, tenant.id, list(types))]


def sessions(db: Database, tenant: SeedTenant) -> list[dict[str, Any]]:
    return rows(db, "SELECT * FROM core.impersonation_session WHERE tenant_id = %s ORDER BY id", tenant.id)


# ---------------------------------------------------------------- رضایت


async def test_an_owner_opens_the_door_for_a_limited_time(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk
) -> None:
    api = await desk.edge.client(tenant_a.owner)
    body = {"valid_hours": 24, "access_mode": "read_only", "reason": " گزارش تراز نمی‌آید ", "ticket_ref": "\u200c"}
    made = await api.post(GRANTS, json=body)
    assert made.status_code == 201, made.text
    grant = made.json()
    assert (grant["state"], grant["access_mode"], grant["grantee_kind"]) == ("active", "read_only", "platform_support")
    assert (grant["reason"], grant["ticket_ref"], grant["max_session_minutes"]) == ("گزارش تراز نمی‌آید", None, 60)
    open_for = datetime.fromisoformat(grant["expires_at"]) - datetime.fromisoformat(grant["starts_at"])
    assert open_for == timedelta(hours=24)
    listed = (await api.get(GRANTS, params={"access_mode": "read_only"})).json()["data"]
    assert listed == [grant]
    ((kind, payload),) = events(db, tenant_a, "core.support_access.granted")
    assert kind == "core.support_access.granted"
    assert payload.keys() == {
        "grant_id", "grantee_kind", "access_mode", "max_session_minutes", "starts_at", "expires_at", "revoked_at",
    }  # fmt: skip
    (entry,) = rows(
        db, "SELECT resource_id, reason FROM core.audit_log WHERE tenant_id = %s AND action = %s", tenant_a.id,
        "core.support_access.grant",
    )  # fmt: skip
    assert (str(entry["resource_id"]), entry["reason"]) == (grant["id"], "گزارش تراز نمی‌آید")


async def test_the_consent_is_not_longer_than_the_workspace_and_its_plan_allow(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk
) -> None:
    api = await desk.edge.client(tenant_a.owner)

    async def allowed(hours: int) -> bool:
        answer = await api.post(GRANTS, json={"valid_hours": hours})
        if answer.status_code == 201:
            return True
        problem = answer.json()
        assert (answer.status_code, problem["code"]) == (422, "core.support_access.too_long")
        assert problem["errors"][0]["pointer"] == "/valid_hours"
        return False

    assert [await allowed(h) for h in (24, 25)] == [True, False]  # پیش‌فرض تنظیم
    key = "/api/v1/core/settings/core.security.support_grant_max_h"
    raised = await api.put(key, json={"value": 72, "level": "tenant"}, headers={"If-None-Match": "*"})
    assert raised.status_code < 300, raised.text
    assert [await allowed(h) for h in (72, 73)] == [True, False]
    plan = ControlDesk()
    state = plan.state_of(tenant_a, support=SupportPolicy(max_grant_hours=12))
    await DesiredStateApplier(plan.documents()).apply(state)
    assert [await allowed(h) for h in (12, 13)] == [True, False]
    reseller = await api.post(GRANTS, json={"valid_hours": 1, "grantee_kind": "reseller"})
    assert (reseller.status_code, reseller.json()["code"]) == (422, "core.support_access.grantee_unavailable")
    everyone = SupportPolicy(grantee_kinds=frozenset({"platform_support", "reseller"}))
    await DesiredStateApplier(plan.documents()).apply(plan.state_of(tenant_a, 2, support=everyone))
    assert (await api.post(GRANTS, json={"valid_hours": 1, "grantee_kind": "reseller"})).status_code == 201


@pytest.mark.parametrize("hours", [0, 169, 2.5, "2", None])
async def test_a_senseless_time_is_refused(tenant_a: SeedTenant, desk: SupportDesk, hours: object) -> None:
    api = await desk.edge.client(tenant_a.owner)
    assert (await api.post(GRANTS, json={"valid_hours": hours})).status_code == 422


@pytest.mark.usefixtures("real_authorizer")
async def test_only_a_person_with_the_right_and_a_fresh_factor_decides(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, desk: SupportDesk
) -> None:
    grant = await desk.consent(tenant_a.owner)
    tired = await desk.edge.client(tenant_a.owner, mfa_at=None)
    for answer in (
        await tired.post(GRANTS, json={"valid_hours": 1}),
        await tired.post(f"{GRANTS}/{grant}/revoke"),
    ):
        assert (answer.status_code, answer.json()["code"]) == (401, "core.auth.mfa_step_up_required")
    member = await desk.edge.client(add_member(db, tenant_a, "کارمند"))
    assert (await member.post(GRANTS, json={"valid_hours": 1})).status_code == 403
    assert (await member.get(SESSIONS)).status_code == 403
    assert (await desk.revoke(tenant_b.owner, grant)).status_code == 404
    assert (await (await desk.edge.client(tenant_b.owner)).get(GRANTS)).json()["data"] == []


# ---------------------------------------------------------------- INV-IMP-01


@pytest.mark.inv("INV-IMP-01")
async def test_support_enters_with_a_consent_and_the_workspace_sees_it(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk
) -> None:
    grant = await desk.consent(tenant_a.owner)
    started = await desk.start(tenant_a, grant, max_minutes=30)
    assert started.status_code == 201, started.text
    body = started.json()
    assert body["token"].startswith("hkp.")
    support = await desk.edge.anonymous(tenant_a.ref)
    support.headers["Authorization"] = f"Bearer {body['token']}"
    assert (await support.get(PAGE)).status_code == 200
    listed = await (await desk.edge.client(tenant_a.owner)).get(SESSIONS)
    (seen,) = listed.json()["data"]
    assert (seen["id"], seen["state"], seen["grant_id"]) == (body["session_id"], "active", grant)
    assert (seen["staff_display_name"], seen["ticket_ref"]) == ("کارمند نمونه", "T-1234")
    assert not {"token_hash", "assertion_jti"} & seen.keys()
    (row,) = sessions(db, tenant_a)
    assert body["token"].encode() not in bytes(row["token_hash"])
    ((_, payload),) = events(db, tenant_a, "core.impersonation.started")
    assert payload.keys() == {"session_id", "grant_id", "staff_id", "mode", "reason"}


@pytest.mark.inv("INV-IMP-01")
async def test_a_session_needs_an_open_consent_of_the_same_kind(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, desk: SupportDesk
) -> None:
    grant = await desk.consent(tenant_a.owner, max_session_minutes=30, valid_hours=1)
    foreign = await desk.consent(tenant_b.owner)
    closed = await desk.consent(tenant_a.owner)
    assert (await desk.revoke(tenant_a.owner, closed)).json()["state"] == "revoked"
    past = await desk.consent(tenant_a.owner)
    with db.admin() as conn:
        conn.execute(
            "UPDATE core.support_access_grant SET expires_at = starts_at + interval '1 ms' WHERE id = %s", (past,)
        )
    expected = {
        "no consent": (await desk.start(tenant_a, str(uuid7())), "no_consent"),
        "of another workspace": (await desk.start(tenant_a, foreign), "no_consent"),
        "revoked": (await desk.start(tenant_a, closed), "no_consent"),
        "past": (await desk.start(tenant_a, past), "no_consent"),
        "another kind": (await desk.start(tenant_a, grant, grantee_kind="reseller"), "no_consent"),
        "too long": (await desk.start(tenant_a, grant, max_minutes=31), "too_long"),
    }
    for name, (answer, code) in expected.items():
        assert (answer.status_code, answer.json()["code"]) == (403, f"core.impersonation.{code}"), name
    assert sessions(db, tenant_a) == sessions(db, tenant_b) == []
    assert (await desk.start(tenant_a, grant, max_minutes=30)).status_code == 201


@pytest.mark.inv("INV-IMP-01")
async def test_an_old_consent_does_not_go_past_a_plan_that_became_stricter(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk
) -> None:
    plan, versions = ControlDesk(), iter(range(1, 10))

    async def allows(**policy: Any) -> None:
        state = plan.state_of(tenant_a, next(versions), support=SupportPolicy(**policy))
        await DesiredStateApplier(plan.documents()).apply(state)

    async def start(**claims: Any) -> tuple[int, str | None]:
        answer = await desk.start(tenant_a, grant, **claims)
        return answer.status_code, answer.json().get("code")

    invalid = (403, "core.impersonation.invalid")
    both = frozenset({"platform_support", "reseller"})
    await allows(grantee_kinds=both)
    grant = await desk.consent(tenant_a.owner, grantee_kind="reseller")
    await allows()
    assert await start(grantee_kind="reseller") == invalid
    await allows(grantee_kinds=both)
    assert await start(grantee_kind="reseller") == (201, None)
    grant = await desk.consent(tenant_a.owner, valid_hours=20, max_session_minutes=480)
    with db.admin() as conn:  # رضایت سه ساعت پیش داده شده است
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "UPDATE core.support_access_grant SET starts_at = starts_at - interval '3 hours',"
            " expires_at = expires_at - interval '3 hours' WHERE id = %s",
            (grant,),
        )
    await allows(max_grant_hours=2)
    assert await start(max_minutes=5) == invalid
    await allows(max_grant_hours=4)
    assert await start(max_minutes=90) == invalid  # جلسه از چهار ساعت می‌گذشت
    assert await start(max_minutes=30) == (201, None)
    assert len(sessions(db, tenant_a)) == 2


async def test_a_support_token_works_only_on_its_own_host_and_only_as_bearer(
    tenant_a: SeedTenant, tenant_b: SeedTenant, desk: SupportDesk
) -> None:
    support = await desk.enter(tenant_a, await desk.consent(tenant_a.owner))
    elsewhere = await desk.edge.anonymous(tenant_b.ref)
    elsewhere.headers["Authorization"] = support.headers["Authorization"]
    assert (await elsewhere.get(PAGE)).status_code == 401
    cookie = await desk.edge.anonymous(tenant_a.ref)
    cookie.headers["Cookie"] = f"__Host-hk_session={support.headers['Authorization'].removeprefix('Bearer ')}"
    assert (await cookie.get(PAGE)).status_code == 401


async def test_switching_support_off_closes_open_sessions(
    tenant_a: SeedTenant, desk: SupportDesk, app_settings: Settings
) -> None:
    support = await desk.enter(tenant_a, await desk.consent(tenant_a.owner))
    async with serving(app_settings, credentials=Credentials()) as off:
        api = await off.anonymous(tenant_a.ref)
        api.headers["Authorization"] = support.headers["Authorization"]
        assert (await api.get(PAGE)).status_code == 401


# ---------------------------------------------------------------- INV-IMP-02


@pytest.mark.inv("INV-IMP-02")
async def test_writing_needs_a_write_consent_a_second_approver_and_a_member(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, desk: SupportDesk
) -> None:
    staff, other = str(uuid7()), str(uuid7())
    owner = str(tenant_a.owner.user_id)
    away = add_member(db, tenant_a, "رفته")
    with db.admin() as conn:
        conn.execute(
            "UPDATE core.tenant_membership SET status = 'suspended' WHERE tenant_id = %s AND user_id = %s",
            (tenant_a.id, away.user_id),
        )
    write: dict[str, Any] = {"mode": "read_write", "staff_id": staff, "write_approver_staff_id": other}
    reading = await desk.consent(tenant_a.owner)
    refused = await desk.start(tenant_a, reading, **write, target_user_id=owner)
    assert (refused.status_code, refused.json()["code"]) == (403, "core.impersonation.no_consent")
    writing = await desk.consent(tenant_a.owner, access_mode="read_write")
    for wrong in (
        {"target_user_id": None},
        {"target_user_id": owner, "write_approver_staff_id": None},
        {"target_user_id": owner, "write_approver_staff_id": staff},
        {"target_user_id": str(tenant_b.owner.user_id)},
        {"target_user_id": str(away.user_id)},
    ):
        answer = await desk.start(tenant_a, writing, **(write | wrong))
        assert 400 <= answer.status_code < 500, (wrong, answer.text)
    assert sessions(db, tenant_a) == []
    support = await desk.enter(tenant_a, writing, **write, target_user_id=owner)
    mine = "/api/v1/me/settings/core.locale"
    noted = await support.put(mine, json={"value": "en-US"}, headers={"If-None-Match": "*"})
    assert noted.status_code < 300, noted.text
    (entry,) = rows(
        db,
        "SELECT actor_kind, actor_user_id, act_staff_id FROM core.audit_log WHERE tenant_id = %s"
        " AND action LIKE 'core.setting%%'",
        tenant_a.id,
    )
    assert (entry["actor_kind"], str(entry["act_staff_id"])) == ("platform_staff", staff)
    assert entry["actor_user_id"] == tenant_a.owner.user_id


# ---------------------------------------------------------------- INV-IMP-03


@pytest.mark.inv("INV-IMP-03")
async def test_an_assertion_opens_one_session(db: Database, tenant_a: SeedTenant, desk: SupportDesk) -> None:
    grant = await desk.consent(tenant_a.owner)
    assertion = desk.control.assertion(tenant_a, grant)
    answers = await race(4, lambda n: desk.present(tenant_a.ref, assertion))
    assert failures(answers) == []
    assert sorted(a.status_code for a in answers if not isinstance(a, Exception)) == [201, 403, 403, 403]
    again = await desk.present(tenant_a.ref, assertion)
    assert (again.status_code, again.json()["code"]) == (403, "core.impersonation.invalid")
    assert len(sessions(db, tenant_a)) == 1


@pytest.mark.inv("INV-IMP-03")
async def test_a_refused_assertion_leaves_nothing_behind(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, desk: SupportDesk
) -> None:
    grant = await desk.consent(tenant_a.owner)
    forged = ControlDesk().assertion(tenant_a, grant)
    for host, assertion in (
        (tenant_a.ref, forged),
        (tenant_b.ref, desk.control.assertion(tenant_a, grant)),
        (tenant_a.ref, "not.an.assertion"),
    ):
        answer = await desk.present(host, assertion)
        assert (answer.status_code, answer.json()["code"]) == (403, "core.impersonation.invalid")
        assert "signature" not in answer.text  # دلیل دقیق فقط در لاگ است
    assert sessions(db, tenant_a) == sessions(db, tenant_b) == []


# ---------------------------------------------------------------- INV-IMP-04


@pytest.mark.inv("INV-IMP-04")
async def test_revoking_ends_open_sessions_at_once(db: Database, tenant_a: SeedTenant, desk: SupportDesk) -> None:
    grant = await desk.consent(tenant_a.owner)
    first, second = await desk.enter(tenant_a, grant), await desk.enter(tenant_a, grant)
    other = await desk.enter(tenant_a, await desk.consent(tenant_a.owner))
    assert (await first.get(PAGE)).status_code == 200
    revoked = await desk.revoke(tenant_a.owner, grant)
    assert (revoked.status_code, revoked.json()["state"]) == (200, "revoked")
    for support in (first, second):
        answer = await support.get(PAGE)
        assert (answer.status_code, answer.json()["code"]) == (401, "core.impersonation.ended")
    assert (await other.get(PAGE)).status_code == 200
    ended = events(db, tenant_a, "core.impersonation.ended")
    assert [payload["reason"] for _, payload in ended] == ["grant_revoked", "grant_revoked"]
    again = await desk.revoke(tenant_a.owner, grant)
    assert (again.status_code, again.json()) == (200, revoked.json())
    assert len(events(db, tenant_a, "core.support_access.revoked")) == 1
    listed = (await (await desk.edge.client(tenant_a.owner)).get(SESSIONS)).json()["data"]
    assert sorted(row["state"] for row in listed) == ["active", "ended", "ended"]


@pytest.mark.inv("INV-IMP-04")
async def test_a_session_that_starts_during_a_revocation_never_survives(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk
) -> None:
    """بی قفل رضایت، آغاز جلسه رضایت پیش از لغو را می‌دید و لغو جلسهٔ هنوز ثبت‌نشده را نمی‌دید."""
    for _ in range(8):
        grant = await desk.consent(tenant_a.owner)
        assertion = desk.control.assertion(tenant_a, grant)

        async def act(n: int, grant: str = grant, assertion: str = assertion) -> int:
            answer = await (desk.present(tenant_a.ref, assertion) if n else desk.revoke(tenant_a.owner, grant))
            return answer.status_code

        results = await race(2, act)
        assert results[0] == 200
        assert results[1] in {201, 403}
    assert [s for s in sessions(db, tenant_a) if s["ended_at"] is None] == []


@pytest.mark.inv("INV-IMP-04")
@pytest.mark.parametrize("revoked_first", [True, False])
async def test_both_orders_of_start_and_revocation(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk, revoked_first: bool
) -> None:
    """دو تراکنش باز، یکی منتظر دیگری: ترتیب معلوم است، نه بخت."""
    grant = await desk.consent(tenant_a.owner)
    service = SupportAccessService(SupportAssertions(MemoryKeyrings(desk.control.authority.keyring())))
    assertion = desk.control.assertion(tenant_a, grant)
    done, leave = asyncio.Event(), asyncio.Event()
    visitor = RequestContext.system(tenant_a.ref, request_id="start")

    async def start(*, first: bool) -> object:
        try:
            async with unit_of_work(visitor, TxMode.WRITE) as uow:
                started = await service.start_session(uow, assertion)
                if first:
                    done.set()
                    await leave.wait()
                return started.session_id
        except ProblemError as exc:
            return exc.code
        finally:
            done.set()

    async def revoke(*, first: bool) -> object:
        try:
            async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
                out = await service.revoke(uow, UUID(grant))
                if first:
                    done.set()
                    await leave.wait()
                return out.state
        finally:
            done.set()

    early = asyncio.create_task(revoke(first=True) if revoked_first else start(first=True))
    await done.wait()
    late = asyncio.create_task(start(first=False) if revoked_first else revoke(first=False))
    try:
        await asyncio.sleep(0.3)
        assert not late.done()  # منتظر قفل رضایت است
    finally:
        leave.set()
    results = [await early, await late]
    if revoked_first:
        assert results[1] is ErrorCode.IMPERSONATION_NO_CONSENT
    assert [s for s in sessions(db, tenant_a) if s["ended_at"] is None] == []


async def test_the_staff_member_ends_the_session(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, desk: SupportDesk
) -> None:
    started = (await desk.start(tenant_a, await desk.consent(tenant_a.owner))).json()
    session = started["session_id"]
    assert (await desk.end(tenant_b, session)).status_code == 404
    assert [(await desk.end(tenant_a, session)).status_code for _ in range(2)] == [204, 204]
    ((_, payload),) = events(db, tenant_a, "core.impersonation.ended")
    assert (payload["session_id"], payload["reason"]) == (session, "staff_ended")


async def test_a_session_past_its_time_is_closed_by_its_own_job(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk
) -> None:
    started = (await desk.start(tenant_a, await desk.consent(tenant_a.owner))).json()
    system = RequestContext.system(tenant_a.ref, request_id="r")
    session_id = UUID(started["session_id"])
    event = EventEnvelope(
        id=uuid7(), type="core.impersonation.started", version=1, tenant_id=tenant_a.id, company_id=None,
        aggregate_type="core.impersonation_session", aggregate_id=session_id, occurred_at=SystemClock().now(),
        actor_user_id=None, request_id=None, payload={},
    )  # fmt: skip
    for _ in range(2):  # تحویل دوباره کار دوم نمی‌سازد
        async with unit_of_work(system, TxMode.WRITE) as uow:
            await watch_expiry(uow, event)
    (job,) = rows(
        db,
        "SELECT id, run_after FROM core.job WHERE tenant_id = %s AND kind = 'core.impersonation.expire'",
        tenant_a.id,
    )
    assert job["run_after"] == datetime.fromisoformat(started["expires_at"])
    ctx = JobContext(job["id"], tenant_a.id, 1, 10, None, None)

    async def run() -> None:
        async with unit_of_work(system, TxMode.WRITE) as uow:
            await expire_session(uow, ExpireIn(session_id=session_id), ctx)

    await run()
    assert sessions(db, tenant_a)[0]["ended_at"] is None  # هنوز مهلت دارد
    with db.admin() as conn:
        conn.execute("UPDATE core.impersonation_session SET expires_at = started_at + interval '1 ms' WHERE id = %s",
                     (session_id,))  # fmt: skip
    support = await desk.edge.anonymous(tenant_a.ref)
    support.headers["Authorization"] = f"Bearer {started['token']}"
    answer = await support.get(PAGE)  # پیش از کار هم بسته است
    assert (answer.status_code, answer.json()["code"]) == (401, "core.impersonation.ended")
    await run()
    await run()
    ((_, payload),) = events(db, tenant_a, "core.impersonation.ended")
    assert payload["reason"] == "expired"
