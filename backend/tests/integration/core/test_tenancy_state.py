"""حالت مطلوب امضاشده (INV-TEN-10): نسخه فقط جلو می‌رود و سند نادرست هیچ اثری ندارد."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from psycopg.rows import dict_row
from sqlalchemy import text
from tests.support.concurrency import failures, race
from tests.support.database import Database
from tests.support.notifications import RecordingSms, offer_sms, reachable, serving_with, using_services
from tests.support.runtime import bench
from tests.support.signing import Authority
from tests.support.tenancy import ControlDesk, wired
from tests.support.tenants import SeedTenant, add_member, ctx_for, fake_mobile

from hesabketab.contracts.control import SignedDoc
from hesabketab.contracts.control.v1 import SMS_CREDIT, EntitlementView
from hesabketab.core.api.notifications import Channel, NotificationService, Recipient
from hesabketab.core.api.tenancy_state import ControlNotReadyError, DesiredStateApplier
from hesabketab.core.jobs.notifications import NOTIFICATION_SEND
from hesabketab.kernel.context import TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.security.signing import Refusal, SigningPurpose, UntrustedDocumentError
from hesabketab.kernel.settings import Settings

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-TEN-10")]
DESK = ControlDesk()


@pytest.fixture(autouse=True)
def _process(db_router: DbRouter) -> Iterator[None]:
    with wired():
        yield


@pytest.fixture
def applier() -> DesiredStateApplier:
    return DesiredStateApplier(DESK.documents())


def stored(db: Database, tenant: SeedTenant) -> dict[str, Any]:
    sql = (
        "SELECT t.status, s.version, s.document, s.signature, s.kid,"
        " (SELECT coalesce(jsonb_object_agg(e.feature_key, jsonb_build_array(e.enabled, e.limit_value, e.enforcement)),"
        "   '{}') FROM core.tenant_entitlement e WHERE e.tenant_id = t.id) AS entitlements,"
        " (SELECT count(*) FROM core.audit_log a WHERE a.tenant_id = t.id"
        "   AND a.action = 'core.tenant.desired_state_applied') AS audited,"
        " (SELECT array_agg(o.payload->>'version' ORDER BY o.id) FROM core.outbox_event o WHERE o.tenant_id = t.id"
        "   AND o.event_type = 'core.tenant.desired_state_applied') AS events"
        " FROM core.tenant t LEFT JOIN core.tenant_desired_state s ON s.tenant_id = t.id WHERE t.id = %s"
    )
    with db.admin() as conn, conn.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(sql, (tenant.id,)).fetchone()
    assert row is not None
    return dict(row)


async def refused(applier: DesiredStateApplier, doc: SignedDoc) -> Refusal:
    with pytest.raises(UntrustedDocumentError) as error:
        await applier.apply(doc)
    return error.value.reason


async def test_the_whole_document_takes_effect_in_one_transaction(
    db: Database, tenant_a: SeedTenant, applier: DesiredStateApplier
) -> None:
    pos = EntitlementView(key="modules.pos")
    seats = EntitlementView(key="core.members.active", limit=5)
    doc = DESK.state_of(tenant_a, status="read_only", entitlements=(pos, seats))
    assert await applier.apply(doc) == "applied"
    row = stored(db, tenant_a)
    assert (row["status"], row["version"], row["kid"]) == ("read_only", 1, doc.kid)
    assert row["document"] == doc.body  # همان متن امضاشده، بایت به بایت
    assert row["entitlements"] == {"modules.pos": [True, None, "hard"], "core.members.active": [True, 5, "hard"]}
    assert (row["audited"], row["events"]) == (1, ["1"])
    back = DESK.state_of(tenant_a, 2, entitlements=(seats,))
    assert await applier.apply(back) == "applied"
    row = stored(db, tenant_a)
    assert (row["status"], row["events"]) == ("active", ["1", "2"])
    assert row["entitlements"] == {"core.members.active": [True, 5, "hard"]}  # جایگزینی کامل، نه افزایش


async def test_older_or_same_documents_are_ignored(
    db: Database, tenant_a: SeedTenant, applier: DesiredStateApplier
) -> None:
    current = DESK.state_of(tenant_a, 5, status="suspended")
    assert await applier.apply(current) == "applied"
    before = stored(db, tenant_a)
    assert await applier.apply(current) == "ignored"
    assert await applier.apply(DESK.state_of(tenant_a, 4)) == "ignored"
    assert await applier.apply(DESK.state_of(tenant_a, 1)) == "ignored"
    assert stored(db, tenant_a) == before


async def test_a_known_version_with_other_content_is_refused(
    db: Database, tenant_a: SeedTenant, applier: DesiredStateApplier
) -> None:
    await applier.apply(DESK.state_of(tenant_a, 5))
    before = stored(db, tenant_a)
    assert await refused(applier, DESK.state_of(tenant_a, 5, status="suspended")) is Refusal.ROLLBACK
    assert stored(db, tenant_a) == before


async def test_untrusted_documents_change_nothing(
    db: Database, tenant_a: SeedTenant, tenant_b: SeedTenant, applier: DesiredStateApplier
) -> None:
    good = DESK.state_of(tenant_a, status="suspended")
    before = stored(db, tenant_a), stored(db, tenant_b)
    stranger = ControlDesk(Authority())
    export_key = DESK.sign(DESK.state(tenant_a.id, tenant_a.ref.slug), purpose=SigningPurpose.EXPORT)
    altered = good.body.replace('"suspended"', '"archived"')
    cases = {
        Refusal.BAD_SIGNATURE: [stranger.state_of(tenant_a), good.model_copy(update={"body": altered})],
        Refusal.WRONG_PURPOSE: [export_key],
        Refusal.WRONG_TARGET: [
            DESK.sign(DESK.state(tenant_a.id, tenant_b.ref.slug)),  # شناسهٔ یکی با نام دیگری
            DESK.sign(DESK.state(tenant_b.id, tenant_a.ref.slug)),
            DESK.state_of(tenant_a, placement={"cell_id": "cell-2", "mode": "shared"}),
        ],
        Refusal.WRONG_KIND: [DESK.sign(DESK.command())],
    }
    for reason, documents in cases.items():
        for doc in documents:
            assert await refused(applier, doc) is reason
    assert (stored(db, tenant_a), stored(db, tenant_b)) == before


async def test_two_versions_at_once_end_with_the_newest(
    db: Database, tenant_a: SeedTenant, applier: DesiredStateApplier
) -> None:
    documents = [
        DESK.state_of(tenant_a, n, entitlements=(EntitlementView(key="core.branches", limit=n),)) for n in range(1, 7)
    ]
    results: list[str | Exception] = [*await race(6, lambda n: applier.apply(documents[n]))]
    assert failures(results) == []
    row = stored(db, tenant_a)
    assert row["version"] == 6
    assert row["entitlements"] == {"core.branches": [True, 6, "hard"]}
    assert row["audited"] == results.count("applied")


async def test_an_archived_tenant_never_comes_back(
    db: Database, tenant_a: SeedTenant, applier: DesiredStateApplier
) -> None:
    await applier.apply(DESK.state_of(tenant_a, status="archived"))
    with pytest.raises(ProblemError) as error:
        await applier.apply(DESK.state_of(tenant_a, 2))
    assert error.value.code is ErrorCode.STATE_INVALID_TRANSITION
    assert (stored(db, tenant_a)["status"], stored(db, tenant_a)["version"]) == ("archived", 1)


async def test_a_state_waits_for_its_moment(db: Database, tenant_a: SeedTenant, applier: DesiredStateApplier) -> None:
    later = datetime.now(UTC) + timedelta(hours=1)  # noqa: TID251 — زمان اثر سند
    with pytest.raises(ControlNotReadyError):
        await applier.apply(DESK.state_of(tenant_a, effective_at=later))
    assert stored(db, tenant_a)["version"] is None


async def test_an_unknown_tenant_is_not_created(applier: DesiredStateApplier) -> None:
    command = DESK.command()
    with pytest.raises(ControlNotReadyError):
        await applier.apply(DESK.sign(DESK.state(command.tenant_id, command.slug)))


@pytest.mark.inv("INV-TEN-02")
async def test_writes_stop_at_once_even_for_a_request_with_a_stale_status(
    db: Database, tenant_a: SeedTenant, applier: DesiredStateApplier
) -> None:
    """نمای مسیریابی این فرایند هنوز `active` می‌گوید؛ حصار پایگاه داده تصمیم می‌گیرد، نه نما."""
    await applier.apply(DESK.state_of(tenant_a, status="read_only"))
    stale = ctx_for(tenant_a.owner)
    assert stale.tenant is not None
    assert stale.tenant.status is TenantStatus.ACTIVE
    with pytest.raises(ProblemError) as error:
        async with unit_of_work(stale, TxMode.WRITE) as uow:
            await uow.session.execute(text("UPDATE core.company SET name = 'x'"))
    assert error.value.code is ErrorCode.TENANT_READ_ONLY
    fresh = replace(stale, tenant=replace(stale.tenant, status=TenantStatus.READ_ONLY))
    async with unit_of_work(fresh, TxMode.READ) as uow:
        assert await uow.session.scalar(text("SELECT count(*) FROM core.company")) == 1


@pytest.mark.fresh_db
async def test_more_sms_credit_releases_the_held_messages(
    db: Database, db_router: DbRouter, tenant_a: SeedTenant, app_settings: Settings, applier: DesiredStateApplier
) -> None:
    offer_sms(db)
    person = add_member(db, tenant_a, "گیرنده")
    reachable(db, person)

    def waiting() -> dict[str, int]:
        with db.admin() as conn:
            sql = "SELECT status, count(*) FROM core.notification WHERE tenant_id = %s AND channel = 'sms' GROUP BY 1"
            return {str(status): int(str(n)) for status, n in conn.execute(sql, (tenant_a.id,)).fetchall()}

    with using_services(serving_with(app_settings, sms=RecordingSms(), prepaid=True)):
        async with unit_of_work(ctx_for(person), TxMode.WRITE) as uow:
            for n in range(3):
                await NotificationService().notify(
                    uow,
                    category="core.system",
                    template_code="core.test_notice",
                    params={"text": f"پیام {n}"},
                    recipients=[Recipient(user_id=person.user_id)],
                    channels={Channel.SMS},
                )
        desk = bench(db, db_router, NOTIFICATION_SEND)
        await desk.work()
        assert waiting() == {"held": 3}
        await applier.apply(DESK.state_of(tenant_a))
        assert waiting() == {"held": 3}  # حالت تازه بی اعتبار تازه
        await applier.apply(DESK.state_of(tenant_a, 2, credit={SMS_CREDIT: 100}))
        assert waiting() == {"pending": 3}
        await desk.work()
        assert waiting() == {"sent": 3}


async def test_a_refused_document_does_not_leak_its_content(
    db: Database, tenant_a: SeedTenant, applier: DesiredStateApplier, capsys: pytest.CaptureFixture[str]
) -> None:
    mobile = fake_mobile()
    body = DESK.command(owner_mobile=mobile).model_dump(mode="json") | {"format": "hkstate/1"}
    with pytest.raises(UntrustedDocumentError) as error:
        await applier.apply(DESK.sign(body))
    out = capsys.readouterr()
    assert mobile not in str(error.value) + out.out + out.err
