"""خروجی کامل داده به دست خود کسب‌وکار: درخواست، ساخت پس‌زمینه، پیشرفت و دانلود (INV-EXP-01، INV-EXP-03؛ ۰۲ §۶)."""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from io import BytesIO
from typing import Any
from uuid import UUID, uuid4

import pytest
from tests.support.audit import act
from tests.support.authz import StandingRole
from tests.support.database import Database
from tests.support.exporting import EXPORTS, Installation
from tests.support.http import EdgeUnderTest, serving
from tests.support.runtime import Bench, bench, job_row, make_due, rows
from tests.support.tenants import Member, SeedTenant, add_member, ctx_for, just_now, open_support_session, set_status

from hesabketab.core.api import export_package
from hesabketab.core.api.export_import import HkxPackage
from hesabketab.core.jobs.export import EXPORT_BUILD
from hesabketab.core.jobs.retention import RETENTION_PURGE, PurgeIn
from hesabketab.kernel.context import Principal, TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.jobs import JobQueue

pytestmark = [pytest.mark.db, pytest.mark.fresh_db]


@pytest.fixture
async def edge(home: Installation, db_router: DbRouter, real_authorizer: None) -> AsyncIterator[EdgeUnderTest]:
    async with serving(home.settings) as running:
        yield running


@pytest.fixture
def factory(db: Database, db_router: DbRouter) -> Bench:
    return bench(db, db_router, EXPORT_BUILD, RETENTION_PURGE)


def once() -> dict[str, str]:
    return {"Idempotency-Key": uuid4().hex}


async def requested(edge: EdgeUnderTest, member: Member, purpose: str = "backup") -> dict[str, Any]:
    api = await edge.client(member)
    answer = await api.post(EXPORTS, json={"purpose": purpose}, headers=once())
    assert answer.status_code == 202, answer.text
    found: dict[str, Any] = answer.json()
    return found


def notices(db: Database) -> list[dict[str, Any]]:
    return rows(db, "SELECT * FROM core.notification WHERE template_code LIKE 'core.export_%%'")


def job_of(db: Database, export: dict[str, Any]) -> UUID:
    [row] = rows(db, "SELECT id FROM core.job WHERE dedupe_key = %s", export["id"])
    return UUID(str(row["id"]))


def age(db: Database, export_id: str) -> None:
    """بسته‌ای که مهلتش گذشته است."""
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "UPDATE core.tenant_export SET expires_at = now() - interval '1 second' WHERE id = %s", (export_id,)
        )


@pytest.mark.inv("INV-EXP-01")
@pytest.mark.inv("INV-EXP-03")
async def test_an_owner_takes_everything_out(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, factory: Bench
) -> None:
    await act(tenant_a, "core.test.one")
    export = await requested(edge, tenant_a.owner)
    assert (export["status"], export["include_secrets"], export["sha256"]) == ("queued", False, None)
    assert export["job_id"] == str(job_of(home.db, export))  # پیشرفت و لغو از همین‌جا
    api = await edge.client(tenant_a.owner)
    early = await api.get(f"{EXPORTS}/{export['id']}/download")
    assert (early.status_code, early.json()["code"]) == (409, "core.export.not_available")
    await factory.work()
    done = (await api.get(f"{EXPORTS}/{export['id']}")).json()
    assert (done["status"], done["error"]) == ("completed", None)
    [row] = rows(home.db, "SELECT * FROM core.tenant_export WHERE id = %s", UUID(export["id"]))
    assert row["object_key"] == f"t/{tenant_a.id}/exports/{export['id']}.hkx"
    assert row["encryption_key_ref"]
    [kept] = home.objects(tenant_a.id)
    on_disk = kept.read_bytes()
    assert b"manifest.json" not in on_disk  # روی دیسک رمز است
    answer = await api.get(f"{EXPORTS}/{export['id']}/download")
    assert answer.status_code == 200, answer.text
    assert (hashlib.sha256(answer.content).hexdigest(), len(answer.content)) == (done["sha256"], done["size_bytes"])
    assert answer.headers["Content-Length"] == str(done["size_bytes"])
    assert answer.headers["Cache-Control"] == "private, no-store"
    assert f'filename="tenant-{tenant_a.ref.slug}-' in answer.headers["Content-Disposition"]
    with HkxPackage(BytesIO(answer.content), home.authority.keyring()) as package:
        assert (package.manifest.tenant.id, package.manifest.secrets) == (tenant_a.id, None)
        assert package.kid == done["signing_key_id"]
    trail = rows(
        home.db, "SELECT action, actor_user_id FROM core.audit_log WHERE action LIKE 'core.export.%%' ORDER BY seq"
    )
    assert [(t["action"], t["actor_user_id"]) for t in trail] == [
        ("core.export.requested", tenant_a.owner.user_id), ("core.export.downloaded", tenant_a.owner.user_id),
    ]  # fmt: skip
    events = rows(home.db, "SELECT payload FROM core.outbox_event WHERE event_type = 'core.export.completed'")
    assert [e["payload"] for e in events] == [{"export_id": export["id"], "purpose": "backup"}]
    [notice] = notices(home.db)
    assert (notice["recipient_user_id"], notice["template_code"]) == (tenant_a.owner.user_id, "core.export_completed")
    assert (notice["resource_type"], str(notice["resource_id"])) == ("core.tenant_export", export["id"])
    assert "{" not in notice["rendered_body"]


@pytest.mark.inv("INV-EXP-01")
async def test_the_right_and_a_recent_second_factor(
    home: Installation, tenant_a: SeedTenant, tenant_b: SeedTenant, edge: EdgeUnderTest, factory: Bench,
    members_can: StandingRole,
) -> None:  # fmt: skip
    export = await requested(edge, tenant_a.owner)
    await factory.work()
    path = f"{EXPORTS}/{export['id']}"
    stale = await edge.client(tenant_a.owner, mfa_at=just_now() - timedelta(hours=2))
    order = {"purpose": "backup"}
    for answer in (await stale.get(path), await stale.get(f"{path}/download"),
                   await stale.post(EXPORTS, json=order, headers=once())):  # fmt: skip
        assert (answer.status_code, answer.json()["code"]) == (401, "core.auth.mfa_step_up_required")
    members_can({"core.member.read"})
    clerk = await edge.client(add_member(home.db, tenant_a, "کارمند"))
    for answer in (await clerk.get(path), await clerk.get(f"{path}/download"),
                   await clerk.post(EXPORTS, json=order, headers=once())):  # fmt: skip
        assert answer.status_code == 403
    neighbour = await edge.client(tenant_b.owner)
    assert (await neighbour.get(path)).status_code == 404
    assert (await neighbour.get(f"{path}/download")).status_code == 404


async def test_support_can_neither_order_nor_download(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, factory: Bench
) -> None:
    """پشتیبان به‌جای مالک هم که باشد خروجی نمی‌گیرد؛ مسیر، سرویس و خود پایگاه داده جدا جدا جلویش را می‌گیرند."""
    export = await requested(edge, tenant_a.owner)
    await factory.work()
    support = open_support_session(home.db, tenant_a, "read_write")
    api = await edge.client(tenant_a.owner, impersonation=support)
    assert (await api.post(EXPORTS, json={"purpose": "backup"}, headers=once())).status_code == 403
    assert (await api.get(f"{EXPORTS}/{export['id']}/download")).status_code == 403


async def test_one_export_at_a_time(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, factory: Bench
) -> None:
    export = await requested(edge, tenant_a.owner)
    api = await edge.client(tenant_a.owner)
    second = await api.post(EXPORTS, json={"purpose": "backup"}, headers=once())
    assert (second.status_code, second.json()["code"]) == (409, "core.export.already_running")
    with home.db.admin() as conn:  # کارگر در آخرین تلاش کشته شده است
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "UPDATE core.job SET status = 'dead', finished_at = now() WHERE id = %s", (job_of(home.db, export),)
        )
    await requested(edge, tenant_a.owner)
    abandoned = (await api.get(f"{EXPORTS}/{export['id']}")).json()
    assert (abandoned["status"], abandoned["error"]) == ("failed", {"code": "core.job.worker_lost"})


@pytest.mark.parametrize("purpose", ["move_to_saas", "move_placement", "offboarding", "x"])
async def test_a_move_is_not_an_order_of_the_customer(purpose: str, tenant_a: SeedTenant, edge: EdgeUnderTest) -> None:
    api = await edge.client(tenant_a.owner)
    assert (await api.post(EXPORTS, json={"purpose": purpose}, headers=once())).status_code == 422


@pytest.mark.parametrize("status", [TenantStatus.READ_ONLY, TenantStatus.SUSPENDED])
async def test_a_business_that_did_not_pay_still_gets_its_data(
    status: TenantStatus, home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, factory: Bench
) -> None:
    ref = set_status(home.db, tenant_a, status)
    owner = replace(tenant_a.owner, tenant=ref)
    export = await requested(edge, owner)
    await factory.work()
    api = await edge.client(owner)
    assert (await api.get(f"{EXPORTS}/{export['id']}/download")).status_code == 200


async def test_the_progress_is_on_the_job(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, factory: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """پیشرفت در میانهٔ کار دیده می‌شود، نه فقط در پایان."""
    seen: list[dict[str, Any]] = []
    export = await requested(edge, tenant_a.owner)
    job_id = job_of(home.db, export)
    original = export_package.HkxExporter.export

    async def watched(self: Any, order: Any, target: Any, *, report: Any = None) -> Any:
        async def told(*args: Any, **values: Any) -> None:
            await report(*args, **values)
            api = await edge.client(tenant_a.owner)
            seen.append((await api.get(f"/api/v1/core/jobs/{job_id}")).json()["progress"])

        return await original(self, order, target, report=told)

    monkeypatch.setattr(export_package.HkxExporter, "export", watched)
    await factory.work()
    assert seen
    assert all(0 <= p["done"] <= p["total"] for p in seen)
    assert [p["done"] for p in seen] == sorted(p["done"] for p in seen)
    assert job_row(home.db, job_id)["status"] == "succeeded"


async def test_a_failure_is_shown_with_its_code_and_nothing_is_kept(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, factory: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError("متن داخلی")

    export = await requested(edge, tenant_a.owner)
    job_id = job_of(home.db, export)
    monkeypatch.setattr(export_package.HkxExporter, "export", broken)
    for _ in range(EXPORT_BUILD.max_attempts):
        await factory.work()
        make_due(home.db, job_id)
    shown = (await (await edge.client(tenant_a.owner)).get(f"{EXPORTS}/{export['id']}")).json()
    assert (shown["status"], shown["error"]) == ("failed", {"code": "core.internal.unexpected"})
    assert home.objects(tenant_a.id) == []
    events = rows(home.db, "SELECT payload FROM core.outbox_event WHERE event_type = 'core.export.failed'")
    assert [e["payload"]["code"] for e in events] == ["core.internal.unexpected"]
    [notice] = notices(home.db)
    assert (notice["recipient_user_id"], notice["template_code"]) == (tenant_a.owner.user_id, "core.export_failed")


async def test_a_cancelled_export_is_over_at_once(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, factory: Bench
) -> None:
    """لغو از صفحهٔ کار است. صدور همان لحظه پایان‌یافته دیده می‌شود، نه «در صف» تا پاک‌سازی شبانه."""
    export = await requested(edge, tenant_a.owner)
    api = await edge.client(tenant_a.owner)
    answer = await api.post(f"/api/v1/core/jobs/{export['job_id']}/cancel", headers=once())
    assert answer.status_code == 200, answer.text
    shown = (await api.get(f"{EXPORTS}/{export['id']}")).json()
    assert (shown["status"], shown["error"]) == ("failed", {"code": "core.export.cancelled"})
    await factory.work()
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        await JobQueue().enqueue(uow, RETENTION_PURGE, PurgeIn())
    await factory.work()
    [row] = rows(home.db, "SELECT status, error FROM core.tenant_export")
    assert (row["status"], row["error"]) == ("failed", {"code": "core.export.cancelled"})
    assert notices(home.db) == []  # کسی که لغو کرده خودش می‌داند
    events = rows(home.db, "SELECT payload FROM core.outbox_event WHERE event_type = 'core.export.failed'")
    assert [e["payload"]["code"] for e in events] == ["core.export.cancelled"]
    await requested(edge, tenant_a.owner)


async def test_a_package_past_its_time_is_gone(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, factory: Bench
) -> None:
    export = await requested(edge, tenant_a.owner)
    await factory.work()
    age(home.db, export["id"])
    api = await edge.client(tenant_a.owner)
    path = f"{EXPORTS}/{export['id']}"
    assert (await api.get(f"{path}/download")).status_code == 409
    async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
        await JobQueue().enqueue(uow, RETENTION_PURGE, PurgeIn())
    await factory.work()
    assert home.objects(tenant_a.id) == []
    [row] = rows(home.db, "SELECT * FROM core.tenant_export")
    assert (row["status"], row["encryption_key_ref"], row["object_key"]) == ("expired", None, None)
    assert (await api.get(path)).json()["status"] == "expired"


async def test_a_damaged_package_is_an_error_not_an_empty_file(
    home: Installation, tenant_a: SeedTenant, edge: EdgeUnderTest, factory: Bench
) -> None:
    export = await requested(edge, tenant_a.owner)
    await factory.work()
    [kept] = home.objects(tenant_a.id)
    kept.write_bytes(b"\x00" + kept.read_bytes()[1:])
    api = await edge.client(tenant_a.owner)
    answer = await api.get(f"{EXPORTS}/{export['id']}/download")
    assert (answer.status_code, answer.json()["code"]) == (409, "core.export.not_available")


async def test_without_a_signing_key_the_answer_says_so(
    home: Installation, tenant_a: SeedTenant, db_router: DbRouter, real_authorizer: None
) -> None:
    signing = home.settings.signing.model_copy(update={"export_key_file": None})
    async with serving(home.settings.model_copy(update={"signing": signing})) as edge:
        api = await edge.client(tenant_a.owner)
        answer = await api.post(EXPORTS, json={"purpose": "backup"}, headers=once())
    assert (answer.status_code, answer.json()["code"]) == (503, "core.export.not_configured")
    assert rows(home.db, "SELECT 1 FROM core.tenant_export") == []


async def test_an_api_key_cannot_take_the_data(tenant_a: SeedTenant, edge: EdgeUnderTest) -> None:
    """راز ماندگاری که شاید لو رفته باشد نباید همهٔ داده را بیرون ببرد."""
    api = await edge.client(
        tenant_a.owner, principal=Principal("service", tenant_a.owner.user_id, api_key_id=uuid4()), mfa_at=None
    )
    answer = await api.post(EXPORTS, json={"purpose": "backup"}, headers=once())
    assert answer.status_code in {401, 403}
