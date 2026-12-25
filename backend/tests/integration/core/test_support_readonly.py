"""جلسهٔ پشتیبانی فقط کمک می‌کند: چیزی نمی‌نویسد، چیزی بیرون نمی‌برد و هر درخواستش دیده می‌شود (INV-IMP-05، D4-2)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any

import httpx
import pytest
from pydantic import BaseModel
from tests.support import tenants
from tests.support.database import Database
from tests.support.notifications import reachable
from tests.support.runtime import rows
from tests.support.support_access import SESSIONS, SupportDesk, support_desk
from tests.support.tenants import SeedTenant, add_member, ctx_for, open_support_session

from hesabketab.contracts.events import EventEnvelope
from hesabketab.core.jobs.notifications import tell_owners_of_support
from hesabketab.kernel.context import RequestContext, TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import AuditEntry, record_audit_apart, unit_of_work
from hesabketab.kernel.http import edge as edge_layer
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.jobs.queue import JobQueue
from hesabketab.kernel.jobs.spec import JobSpec, QueueName
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import SystemClock

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("db_router"), pytest.mark.inv("INV-IMP-05")]
PAGE = "/api/v1/core/settings"
PAUSED = (TenantStatus.READ_ONLY, TenantStatus.SUSPENDED)


@pytest.fixture
async def desk(app_settings: Settings, db_router: DbRouter) -> AsyncIterator[SupportDesk]:
    async with support_desk(app_settings) as running:
        yield running


def requests(db: Database, tenant: SeedTenant) -> list[dict[str, Any]]:
    sql = """SELECT actor_kind, act_staff_id, impersonation_session_id, resource_id, outcome, details::jsonb AS details
               FROM core.audit_log WHERE tenant_id = %s AND action = 'core.impersonation.request' ORDER BY seq"""
    return rows(db, sql, tenant.id)


def allow_audit_rows(db: Database) -> None:
    """ردیفی که بازبینی دونفره باید بپذیرد (ADR 0018)؛ این‌جا فقط در پایگاه خود این آزمون است."""
    with db.admin() as conn:
        conn.execute(
            "INSERT INTO core.tenant_write_allowlist (executor_kind, name_pattern, mode, statuses, reason)"
            " VALUES ('route', 'core.audit.append', 'write', '{read_only,suspended}', 'only in this test')"
        )


async def test_every_request_of_a_session_is_in_the_audit_log(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk
) -> None:
    staff = str(uuid7())
    support = await desk.enter(tenant_a, await desk.consent(tenant_a.owner), staff_id=staff)
    assert (await support.get(PAGE)).status_code == 200
    assert (await support.get(SESSIONS, params={"sort": "-started_at"})).status_code == 403
    assert (await support.get("/api/v1/core/no-such-page", params={"q": "۰۹۱۲۰۰۰۰۰۰۰"})).status_code == 404
    seen = requests(db, tenant_a)
    (session,) = rows(db, "SELECT id FROM core.impersonation_session WHERE tenant_id = %s", tenant_a.id)
    assert [(r["details"], r["outcome"]) for r in seen] == [
        ({"method": "GET", "path": PAGE, "status": 200}, "success"),
        ({"method": "GET", "path": SESSIONS, "status": 403}, "denied"),
        ({"method": "GET", "path": "/api/v1/core/no-such-page", "status": 404}, "success"),  # متن جست‌وجو نیست
    ]
    assert {(r["actor_kind"], str(r["act_staff_id"])) for r in seen} == {("platform_staff", staff)}
    assert {r["impersonation_session_id"] for r in seen} == {r["resource_id"] for r in seen} == {session["id"]}
    with db.connect("hk_app") as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        assert conn.execute("SELECT count(*) FROM core.audit_verify()").fetchone() == (0,)


@pytest.mark.parametrize("failure", [ProblemError(ErrorCode.TENANT_READ_ONLY), RuntimeError("the disk is full")])
async def test_a_request_that_cannot_be_recorded_gets_no_answer(
    tenant_a: SeedTenant, desk: SupportDesk, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    support = await desk.enter(tenant_a, await desk.consent(tenant_a.owner))

    async def broken(*_: object) -> None:
        raise failure

    monkeypatch.setattr(edge_layer, "record_audit_apart", broken)
    answer = await support.get(PAGE)
    expected = (423, "core.tenant.read_only") if isinstance(failure, ProblemError) else (500, "core.internal.invariant")
    assert (answer.status_code, answer.json()["code"]) == expected
    assert "data" not in answer.json()


@pytest.mark.parametrize("broken_row", ["core.impersonation.change_attempt", "core.impersonation.request"])
async def test_a_change_is_never_made_without_a_trace(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk, monkeypatch: pytest.MonkeyPatch, broken_row: str
) -> None:
    """ردیف پیش از کار نوشته نشد: کار هم نشد. ردیف نتیجه نوشته نشد: کار شده است و پاسخ هم همان را می‌گوید."""
    grant = await desk.consent(tenant_a.owner, access_mode="read_write")
    support = await desk.enter(
        tenant_a, grant, mode="read_write", target_user_id=str(tenant_a.owner.user_id),
        write_approver_staff_id=str(uuid7()),
    )  # fmt: skip
    real = record_audit_apart

    async def broken(ctx: RequestContext, entries: Sequence[AuditEntry]) -> None:
        if entries[0].action == broken_row:
            raise RuntimeError("the disk is full")
        await real(ctx, entries)

    async def change(value: str, version: dict[str, str]) -> httpx.Response:
        return await support.put("/api/v1/me/settings/core.locale", json={"value": value}, headers=version)

    monkeypatch.setattr(edge_layer, "record_audit_apart", broken)
    answer = await change("en-US", {"If-None-Match": "*"})
    stored = rows(db, "SELECT value FROM core.setting_value WHERE tenant_id = %s", tenant_a.id)
    if broken_row == "core.impersonation.change_attempt":
        assert (answer.status_code, answer.json()["code"]) == (500, "core.internal.invariant")
        assert stored == []
    else:
        assert (answer.status_code, stored) == (200, [{"value": "en-US"}])
    monkeypatch.setattr(edge_layer, "record_audit_apart", real)
    assert (await support.get(PAGE)).status_code == 200
    attempted = (
        "core.impersonation.change_attempt",
        {"method": "PUT", "path": "/api/v1/me/settings/core.locale"},
    )
    looked = ("core.impersonation.request", {"method": "GET", "path": PAGE, "status": 200})
    trail = rows(
        db,
        "SELECT action, details::jsonb AS d FROM core.audit_log WHERE tenant_id = %s AND action IN"
        " ('core.impersonation.change_attempt', 'core.impersonation.request') ORDER BY seq",
        tenant_a.id,
    )
    assert [(row["action"], row["d"]) for row in trail] == ([attempted, looked] if stored else [looked])


async def test_a_read_only_session_writes_nothing(db: Database, tenant_a: SeedTenant, desk: SupportDesk) -> None:
    owner = str(tenant_a.owner.user_id)
    support = await desk.enter(tenant_a, await desk.consent(tenant_a.owner), target_user_id=owner)
    refused = await support.put("/api/v1/me/settings/core.locale", json={"value": "en-US"},
                                headers={"If-None-Match": "*"})  # fmt: skip
    assert refused.status_code == 403
    assert not rows(db, "SELECT 1 FROM core.setting_value WHERE tenant_id = %s", tenant_a.id)


async def test_support_without_a_member_finds_the_companies_but_has_no_account(
    tenant_a: SeedTenant, desk: SupportDesk
) -> None:
    support = await desk.enter(tenant_a, await desk.consent(tenant_a.owner))
    found = {}
    for kind in ("companies", "branches"):
        answer = await support.get(f"/api/v1/me/{kind}")
        assert answer.status_code == 200, answer.text
        found[kind] = [row["id"] for row in answer.json()["data"]]
    assert found == {"companies": [str(tenant_a.company_id)], "branches": [str(tenant_a.branch_id)]}
    assert (await support.get("/api/v1/core/companies")).status_code == 403  # هویت قانونی شرکت مال مدیر آن است
    assert (await support.get("/api/v1/me")).status_code == 403


@pytest.mark.parametrize("mode", ["read_only", "read_write"])
async def test_the_personal_account_of_the_member_stays_closed(
    tenant_a: SeedTenant, desk: SupportDesk, mode: str
) -> None:
    """پشتیبان به‌جای عضو است ولی نشست‌ها، کسب‌وکارهای دیگر، رمز و رمزساز او از آنِ خود اوست."""
    owner = str(tenant_a.owner.user_id)
    grant = await desk.consent(tenant_a.owner, access_mode="read_write")
    support = await desk.enter(
        tenant_a, grant, mode=mode, target_user_id=owner,
        write_approver_staff_id=str(uuid7()) if mode == "read_write" else None,
    )  # fmt: skip
    me = (await support.get("/api/v1/me")).json()  # صفحه نام و کسب‌وکار را لازم دارد، نه شماره و رمز او را
    personal = ("phone", "email", "has_password", "totp_enabled", "recovery_codes", "session")
    assert (me["id"], {me[name] for name in personal}) == (owner, {None})
    for path in ("/sessions", "/tenants", "/security-events"):
        assert (await support.get(f"/api/v1/me{path}")).status_code == 403, path
    for method, path, body in (
        ("PATCH", "/api/v1/me", {"display_name": "دیگری"}),
        ("POST", "/api/v1/auth/logout-all", None),
        ("POST", "/api/v1/auth/totp", {}),
        ("POST", "/api/v1/auth/password/change", {"new_password": tenant_a.id.hex}),
        ("DELETE", "/api/v1/auth/totp", None),
        ("POST", "/api/v1/auth/recovery-codes", None),
        ("POST", "/api/v1/auth/switch-tenant", {"tenant_id": str(tenant_a.id)}),
    ):
        answer = await support.request(method, path, json=body, headers={"If-Match": '"1"'})
        assert answer.status_code in {401, 403}, (path, answer.text)
    stream = await support.get("/api/v1/events/stream", params={"topics": "jobs"})
    assert stream.status_code == 403


@pytest.mark.usefixtures("db_router")
@pytest.mark.parametrize("mode", ["read_only", "read_write"])
async def test_nothing_leaves_the_workspace_in_a_session(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk, mode: str
) -> None:
    owner = str(tenant_a.owner.user_id)
    grant = await desk.consent(tenant_a.owner, access_mode="read_write")
    approver = str(uuid7()) if mode == "read_write" else None
    support = await desk.enter(tenant_a, grant, mode=mode, target_user_id=owner, write_approver_staff_id=approver)
    for path in ("/api/v1/core/audit/exports", "/api/v1/core/exports"):
        answer = await support.post(path, json={"purpose": "backup"}, headers={"Idempotency-Key": "k" * 20})
        assert answer.status_code in {403, 404, 422}, answer.text

    class Nothing(BaseModel):
        pass

    async def never(*_: object) -> None: ...

    spec = JobSpec(kind="core.export.probe", queue=QueueName.HEAVY, payload_model=Nothing, handler=never)
    ctx = ctx_for(tenant_a.owner, impersonation=open_support_session(db, tenant_a, "read_write"))
    with pytest.raises(ProblemError) as error:
        async with unit_of_work(ctx, TxMode.WRITE) as uow:
            await JobQueue().enqueue(uow, spec, Nothing())
    assert error.value.code is ErrorCode.IMPERSONATION_EXPORT_FORBIDDEN


# ---------------------------------------------------------------- کسب‌وکار فقط‌خواندنی، معلق و در حال خروج


@pytest.mark.fresh_db
@pytest.mark.parametrize("status", PAUSED)
async def test_support_helps_a_paused_workspace_and_only_reads(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk, status: TenantStatus
) -> None:
    grant = await desk.consent(tenant_a.owner, access_mode="read_write")
    tenants.set_status(db, tenant_a, status)
    write = {"target_user_id": str(tenant_a.owner.user_id), "write_approver_staff_id": str(uuid7())}
    refused = await desk.start(tenant_a, grant, mode="read_write", **write)
    assert (refused.status_code, refused.json()["code"]) == (403, "core.impersonation.tenant_status")
    support = await desk.enter(tenant_a, grant)
    unseen = await support.get(PAGE)  # تا بازبینی دونفره: درخواستی که ممیزی نمی‌شود پاسخ نمی‌گیرد (برنامه §۴.۲)
    assert (unseen.status_code, unseen.json()["code"]) == (423, "core.tenant.read_only")
    assert requests(db, tenant_a) == []
    allow_audit_rows(db)
    assert (await support.get(PAGE)).status_code == 200
    ((details, outcome),) = [(r["details"], r["outcome"]) for r in requests(db, tenant_a)]
    assert (details["status"], outcome) == (200, "success")
    (notice,) = rows(
        db, "SELECT recipient_user_id FROM core.notification WHERE tenant_id = %s AND category = 'core.support'",
        tenant_a.id,
    )  # fmt: skip
    assert notice["recipient_user_id"] == tenant_a.owner.user_id  # همان لحظه، نه پس از بازگشت مشترک رویداد


@pytest.mark.fresh_db
async def test_a_workspace_on_its_way_out_has_no_support(db: Database, tenant_a: SeedTenant, desk: SupportDesk) -> None:
    allow_audit_rows(db)
    grant = await desk.consent(tenant_a.owner)
    before = await desk.enter(tenant_a, grant)
    tenants.set_status(db, tenant_a, TenantStatus.EXPORTING)
    refused = await desk.start(tenant_a, grant)
    assert (refused.status_code, refused.json()["code"]) == (423, "core.tenant.read_only")
    assert (await before.get(PAGE)).status_code == 423  # جلسه‌ای که پیش از آن باز شده بود هم چیزی نمی‌بیند
    assert len(rows(db, "SELECT 1 FROM core.impersonation_session WHERE tenant_id = %s", tenant_a.id)) == 1


# ---------------------------------------------------------------- خبر مالکان


async def test_every_owner_hears_of_it_in_the_app_and_by_text(
    db: Database, tenant_a: SeedTenant, desk: SupportDesk
) -> None:
    second, member = add_member(db, tenant_a, "شریک"), add_member(db, tenant_a, "کارمند")
    with db.admin() as conn:
        conn.execute("UPDATE core.tenant_membership SET is_owner = true WHERE user_id = %s", (second.user_id,))
    for owner in (tenant_a.owner, second, member):
        reachable(db, owner, prefers=None)
    started = (await desk.start(tenant_a, await desk.consent(tenant_a.owner))).json()
    sql = """SELECT channel, recipient_user_id, rendered_body, params FROM core.notification
              WHERE tenant_id = %s AND strpos(dedupe_key, %s) > 0 ORDER BY channel, recipient_user_id"""
    told = rows(db, sql, tenant_a.id, started["session_id"])
    owners = sorted([tenant_a.owner.user_id, second.user_id])
    assert [(r["channel"], r["recipient_user_id"]) for r in told] == [("in_app", o) for o in owners]
    event = EventEnvelope(
        id=uuid7(), type="core.impersonation.started", version=1, tenant_id=tenant_a.id, company_id=None,
        aggregate_type="core.impersonation_session", aggregate_id=started["session_id"],
        occurred_at=SystemClock().now(), actor_user_id=None, request_id=None, payload={},
    )  # fmt: skip
    for _ in range(2):
        async with unit_of_work(RequestContext.system(tenant_a.ref, request_id="r"), TxMode.WRITE) as uow:
            await tell_owners_of_support(uow, event)
    told = rows(db, sql, tenant_a.id, started["session_id"])
    expected = [("in_app", o) for o in owners] + [("sms", o) for o in owners]
    assert [(r["channel"], r["recipient_user_id"]) for r in told] == expected
    texts = [r for r in told if r["channel"] == "sms"]
    assert all("کارمند نمونه" in r["rendered_body"] and "۱۴۰" in r["rendered_body"] for r in texts)
    assert all(r["params"].keys() == {"staff", "until"} for r in texts)  # دلیل، که متن آزاد است، به پیامک نمی‌رود
