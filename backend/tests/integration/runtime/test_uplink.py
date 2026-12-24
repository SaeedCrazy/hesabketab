"""دستهٔ uplink با دو پایگاه داده: سلول و صفحهٔ کنترل واقعی (INV-OPS-14، RV-ARCH-06؛ ۰۱ §۵-۷)."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, override
from uuid import UUID, uuid4

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tests.support.database import Database
from tests.support.runtime import Noted, expire_deliveries, publish, rows
from tests.support.tenants import SeedTenant, set_status

from hesabketab.contracts.uplink.v1 import UplinkBatch, uplink_batch_id
from hesabketab.core.infra.jobs import TenantReader
from hesabketab.kernel.context import TenantStatus
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.events import DeliveryStore
from hesabketab.kernel.jobs.runner import Outcome
from hesabketab.kernel.jobs.store import JobStore
from hesabketab.platform_link.jobs import uplink
from hesabketab.platform_link.jobs.uplink import (
    SUBSCRIBER,
    UplinkDispatcher,
    UplinkRejectedError,
    UplinkSource,
    payload_digest,
)

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-OPS-14")]


class CellKey:
    """کلید آزمایشی تازه؛ در هیچ فایلی نیست."""

    def __init__(self) -> None:
        self._key = Ed25519PrivateKey.generate()

    def sign(self, digest: bytes) -> bytes:
        return self._key.sign(digest)

    def verify(self, batch: UplinkBatch) -> None:
        self._key.public_key().verify(base64.b64decode(batch.signature), payload_digest(batch.items))


@dataclass
class ControlPlane:
    """گیرندهٔ دسته روی پایگاه دادهٔ واقعی صفحهٔ کنترل: نگهبان‌های همان `platform.uplink_batch`."""

    dsn: str
    key: CellKey
    cell_id: str
    received: list[UplinkBatch] = field(default_factory=list)
    accepted: list[bool] = field(default_factory=list)  # False: همان دسته پیش‌تر رسیده بود
    fault: Exception | None = None
    after: Callable[[], None] = lambda: None

    async def send(self, batch: UplinkBatch) -> None:
        self.received.append(batch)
        if self.fault is not None:
            raise self.fault
        self.key.verify(batch)
        with psycopg.connect(self.dsn) as conn:
            try:
                done = conn.execute(
                    "INSERT INTO platform.uplink_batch"
                    " (batch_id, source_kind, source_id, tenant_id, kind, item_count, payload_sha256)"
                    " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (batch_id) DO NOTHING",
                    (batch.batch_id, batch.source_kind, batch.source_id, batch.tenant_id, batch.kind,
                     len(batch.items), payload_digest(batch.items)),
                )  # fmt: skip
            except psycopg.Error as exc:
                raise UplinkRejectedError(str(exc.diag.message_primary)) from exc
        self.accepted.append(done.rowcount == 1)
        self.after()


@pytest.fixture
def control(control_plane_db: tuple[str, str], tenant_a: SeedTenant) -> ControlPlane:
    _, dsn = control_plane_db
    cell = f"cell-{uuid4().hex[:8]}"
    with psycopg.connect(dsn) as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "INSERT INTO platform.cell (id, kind, provider, region, status, dsn_ref, control_pubkey, control_kid)"
            " VALUES (%s, 'pooled', 'test', 'thr', 'active', 'openbao://kv/cells/test/dsn', %s, 'test-k1')",
            (cell, b"\x11" * 32),
        )
        conn.execute(
            "INSERT INTO platform.tenant (id, slug, display_name, deployment) VALUES (%s, %s, 'آزمون', 'saas_shared')",
            (tenant_a.id, tenant_a.ref.slug),
        )
        conn.execute(
            "INSERT INTO platform.tenant_placement (tenant_id, slug, cell_id, mode, state)"
            " VALUES (%s, %s, %s, 'pooled', 'active')",
            (tenant_a.id, tenant_a.ref.slug, cell),
        )
    return ControlPlane(dsn, CellKey(), cell)


@pytest.fixture
def dispatcher(db: Database, db_router: DbRouter, control: ControlPlane) -> UplinkDispatcher:
    with db.admin() as conn:  # رویدادهای راه‌اندازی مستأجر موضوع این آزمون‌ها نیستند
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("DELETE FROM core.outbox_delivery")
    return UplinkDispatcher(
        DeliveryStore(db_router.dispatcher, worker="uplink-1"),
        TenantReader(),
        control,
        control.key,
        UplinkSource("cell", control.cell_id),
        cell_id=db_router.cell_id,
    )


def states(db: Database) -> dict[str, tuple[str, int]]:
    sql = (
        "SELECT e.payload->>'text' AS t, d.status, d.attempts FROM core.outbox_delivery d"
        " JOIN core.outbox_event e ON e.id = d.event_id WHERE d.subscriber = 'uplink'"
    )
    return {r["t"]: (r["status"], r["attempts"]) for r in rows(db, sql)}


def due_again(db: Database) -> None:
    with db.admin() as conn:
        conn.execute("UPDATE core.outbox_delivery SET next_attempt_at = now() WHERE status = 'pending'")


async def test_a_batch_carries_the_claimed_events_in_order(
    db: Database, control: ControlPlane, dispatcher: UplinkDispatcher, tenant_a: SeedTenant
) -> None:
    await publish(tenant_a, "یک", "دو")
    await publish(tenant_a, "سه")
    [run] = await dispatcher.run_once()
    [batch] = control.received
    assert (run.outcome, run.batch_id) == (Outcome.SUCCEEDED, batch.batch_id)
    texts = [item["payload"]["text"] for item in batch.items]  # type: ignore[index,call-overload]
    assert texts == ["یک", "دو", "سه"]
    ids = [UUID(str(item["id"])) for item in batch.items]
    assert batch.batch_id == uplink_batch_id(tenant_a.id, "events", reversed(ids))
    assert (batch.tenant_id, batch.source_id, batch.kind) == (tenant_a.id, control.cell_id, "events")
    assert {item["type"] for item in batch.items} == {Noted.EVENT_TYPE}
    assert states(db) == dict.fromkeys(["یک", "دو", "سه"], ("done", 1))
    assert await dispatcher.run_once() == []


async def fail_commit(db: Database, dispatcher: UplinkDispatcher, control: ControlPlane) -> UplinkBatch:
    """صفحهٔ کنترل می‌پذیرد، ولی پیش از COMMIT سلول lease تمام شده و درو تحویل‌ها را برگردانده است."""

    def interrupted() -> None:
        expire_deliveries(db, SUBSCRIBER)
        with db.connect("hk_dispatcher") as conn:
            conn.execute("SELECT core.job_reap_expired(500)")

    control.after = interrupted
    [run] = await dispatcher.run_once()
    control.after = lambda: None
    assert (run.outcome, run.done) == (Outcome.LOST, frozenset())
    due_again(db)
    return control.received[-1]


async def test_same_set_same_batch_id_and_hash(
    db: Database, control: ControlPlane, dispatcher: UplinkDispatcher, tenant_a: SeedTenant
) -> None:
    await publish(tenant_a, "یک", "دو")
    first = await fail_commit(db, dispatcher, control)
    [run] = await dispatcher.run_once()
    assert run.outcome is Outcome.SUCCEEDED
    second = control.received[-1]
    assert (second.batch_id, payload_digest(second.items)) == (first.batch_id, payload_digest(first.items))
    assert control.accepted == [True, False]  # بار دوم بی‌اثر پذیرفته شد
    assert states(db) == {"یک": ("done", 2), "دو": ("done", 2)}


async def test_retry_after_commit_failure_new_set_no_conflict(
    db: Database, control: ControlPlane, dispatcher: UplinkDispatcher, tenant_a: SeedTenant
) -> None:
    await publish(tenant_a, "یک")
    first = await fail_commit(db, dispatcher, control)
    await publish(tenant_a, "تازه")
    [run] = await dispatcher.run_once()
    second = control.received[-1]
    assert run.outcome is Outcome.SUCCEEDED
    assert second.batch_id != first.batch_id
    assert (len(first.items), len(second.items), control.accepted) == (1, 2, [True, True])
    assert first.items[0] in second.items  # قلم تکراری بایت به بایت همان است؛ کلید قلم آن را بی‌اثر می‌کند
    assert {s for s, _ in states(db).values()} == {"done"}


async def test_unclaimed_delivery_never_batched(
    db: Database, control: ControlPlane, dispatcher: UplinkDispatcher, tenant_a: SeedTenant, db_router: DbRouter
) -> None:
    """رویدادی که وسط ارسال commit می‌شود در این دسته نیست و `pending` می‌ماند."""
    await publish(tenant_a, "برداشته")
    late: list[Any] = []

    class Slow(ControlPlane):
        @override
        async def send(self, batch: UplinkBatch) -> None:
            running = {t: s for t, (s, _) in states(db).items()}
            assert running == {"برداشته": "running"}  # پیش از ارسال lease دارد
            late.append(await publish(tenant_a, "دیررس"))
            await super().send(batch)

    slow = Slow(control.dsn, control.key, control.cell_id)
    dispatcher._sender = slow
    [run] = await dispatcher.run_once()
    assert run.outcome is Outcome.SUCCEEDED
    assert len(slow.received[0].items) == 1
    assert states(db) == {"برداشته": ("done", 1), "دیررس": ("pending", 0)}


async def test_an_unreachable_control_plane_never_kills_events(
    db: Database, control: ControlPlane, dispatcher: UplinkDispatcher, tenant_a: SeedTenant
) -> None:
    await publish(tenant_a, "یک")
    control.fault = ConnectionError("refused")
    for _ in range(30):  # بیش از سقف ۲۵ تلاش مشترک
        [run] = await dispatcher.run_once()
        assert run.outcome is Outcome.PAUSED
        due_again(db)
    assert states(db) == {"یک": ("pending", 0)}
    [row] = rows(db, "SELECT last_error FROM core.outbox_delivery WHERE subscriber = 'uplink'")
    assert row["last_error"]["code"] == "uplink_unreachable"
    control.fault = None
    [run] = await dispatcher.run_once()
    assert run.outcome is Outcome.SUCCEEDED


async def test_an_outage_stops_the_cycle_and_kills_nothing(
    db: Database, control: ControlPlane, dispatcher: UplinkDispatcher, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    """یک ارسال بی‌پاسخ بس است: مستأجرهای بعدی منتظر مهلت خود نمی‌مانند، lease نمی‌سوزد و تلاشی شمرده نمی‌شود."""
    control.fault = TimeoutError()
    for text in ("یک", "دو"):
        await publish(tenant_a, f"الف {text}")
        await publish(tenant_b, f"ب {text}")
    set_status(db, tenant_b, TenantStatus.SUSPENDED)
    for _ in range(27):  # بیش از سقف ۲۵ تلاش مشترک
        runs = await dispatcher.run_once()
        assert [r.outcome for r in runs] == [Outcome.PAUSED, Outcome.PAUSED]
        due_again(db)
    assert len(control.received) == 27
    assert set(states(db).values()) == {("pending", 0)}


@pytest.mark.parametrize("stolen", [False, True])
async def test_a_slow_send_does_not_burn_the_lease_of_the_next_tenant(
    db: Database,
    control: ControlPlane,
    tenant_a: SeedTenant,
    tenant_b: SeedTenant,
    db_router: DbRouter,
    monkeypatch: pytest.MonkeyPatch,
    *,
    stolen: bool,
) -> None:
    """پیش از هر ارسال، lease مانده‌ها تمدید می‌شود و دسته‌ای که دیگر مال این فرایند نیست فرستاده نمی‌شود."""
    monkeypatch.setattr(uplink, "RENEW_SHARE", 0.05)
    left: list[timedelta] = []

    class Slow(ControlPlane):
        @override
        async def send(self, batch: UplinkBatch) -> None:
            self.received.append(batch)
            sql = "SELECT min(lease_expires_at) - now() AS t FROM core.outbox_delivery WHERE tenant_id = %s"
            left.append(rows(db, sql, batch.tenant_id)[0]["t"])
            if len(self.received) == 1:
                await asyncio.sleep(1)
                if stolen:
                    expire_deliveries(db, SUBSCRIBER)
                    await JobStore(db_router.dispatcher).reap()

    await publish(tenant_a, "الف")
    await publish(tenant_b, "ب")
    slow = Slow(control.dsn, control.key, control.cell_id)
    dispatcher = UplinkDispatcher(
        DeliveryStore(db_router.dispatcher, worker="uplink-1", lease=timedelta(seconds=10)),
        TenantReader(),
        slow,
        control.key,
        UplinkSource("cell", control.cell_id),
        cell_id=db_router.cell_id,
    )
    outcomes = [r.outcome for r in await dispatcher.run_once()]
    if stolen:
        assert (len(slow.received), outcomes) == (1, [Outcome.LOST, Outcome.LOST])
    else:
        assert (len(slow.received), outcomes) == (2, [Outcome.SUCCEEDED, Outcome.SUCCEEDED])
        assert left[1] > timedelta(seconds=9.5)


async def test_an_event_that_has_no_canonical_form_fails_alone(
    db: Database, control: ControlPlane, dispatcher: UplinkDispatcher, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    """عدد بزرگ‌تر از ۲^۵۳ در RFC 8785 جایی ندارد؛ پیش‌تر یک رویداد این‌چنینی uplink همهٔ مستأجرها را می‌خواباند."""
    await publish(tenant_a, "سالم", "خراب")
    await publish(tenant_b, "همسایه")
    with db.admin() as conn:
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "UPDATE core.outbox_event SET payload = payload || '{\"count\": 9007199254740993}'"
            " WHERE payload->>'text' = 'خراب'"
        )
        conn.execute("UPDATE core.event_subscriber SET max_attempts = 2 WHERE subscriber = 'uplink'")
    runs = {r.tenant_id: r.outcome for r in await dispatcher.run_once()}
    assert runs[tenant_a.id] is Outcome.SUCCEEDED
    assert tenant_b.id in runs
    assert (states(db)["سالم"], states(db)["خراب"]) == (("done", 1), ("pending", 1))
    due_again(db)
    await dispatcher.run_once()
    assert states(db)["خراب"] == ("dead", 2)
    [row] = rows(
        db,
        "SELECT d.last_error FROM core.outbox_delivery d JOIN core.outbox_event e ON e.id = d.event_id"
        " WHERE d.subscriber = 'uplink' AND e.payload->>'text' = 'خراب'",
    )
    assert row["last_error"]["code"] == "uplink_event_unencodable"


async def test_a_broken_signing_key_keeps_every_event(
    db: Database, control: ControlPlane, dispatcher: UplinkDispatcher, tenant_a: SeedTenant
) -> None:
    class Broken:
        def sign(self, digest: bytes) -> bytes:
            raise PermissionError("the key file cannot be read")

    await publish(tenant_a, "یک")
    dispatcher._signer = Broken()
    [run] = await dispatcher.run_once()
    assert (run.outcome, run.batch_id, control.received) == (Outcome.PAUSED, None, [])
    assert states(db) == {"یک": ("pending", 0)}


async def test_a_rejected_batch_uses_up_its_attempts(
    db: Database, control: ControlPlane, dispatcher: UplinkDispatcher, tenant_a: SeedTenant
) -> None:
    with db.admin() as conn:
        conn.execute("UPDATE core.event_subscriber SET max_attempts = 2 WHERE subscriber = 'uplink'")
    dispatcher._source = UplinkSource("cell", "cell-unknown")
    await publish(tenant_a, "یک")
    [run] = await dispatcher.run_once()
    assert (run.outcome, states(db)) == (Outcome.RETRY, {"یک": ("pending", 1)})
    [row] = rows(db, "SELECT last_error, next_attempt_at - now() AS wait FROM core.outbox_delivery")
    assert "HK_PLT_UPLINK_FOREIGN_SOURCE" in row["last_error"]["code"]
    assert row["wait"] > timedelta(seconds=5)
    due_again(db)
    [run] = await dispatcher.run_once()
    assert (run.outcome, states(db)) == (Outcome.DEAD, {"یک": ("dead", 2)})


@pytest.mark.parametrize("status", [TenantStatus.READ_ONLY, TenantStatus.SUSPENDED, TenantStatus.EXPORTING])
async def test_uplink_runs_for_an_inactive_tenant(
    db: Database, dispatcher: UplinkDispatcher, tenant_a: SeedTenant, status: TenantStatus
) -> None:
    """مصرف و سلامت رویدادهای ثبت‌شده باید برسد: حصار پایگاه داده نوشتن پایان همهٔ دسته را می‌پذیرد."""
    await publish(tenant_a, "یک", "دو", "سه")
    set_status(db, tenant_a, status)
    [run] = await dispatcher.run_once()
    assert (run.outcome, len(run.done)) == (Outcome.SUCCEEDED, 3)


async def test_each_tenant_has_its_own_batch(
    db: Database, control: ControlPlane, dispatcher: UplinkDispatcher, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    await publish(tenant_a, "الف")
    await publish(tenant_b, "ب")
    runs = {r.tenant_id: r.outcome for r in await dispatcher.run_once()}
    # مستأجر ب در صفحهٔ کنترل مال این سلول نیست و رد می‌شود؛ ردش جلوی دستهٔ الف را نمی‌گیرد
    assert runs[tenant_a.id] is Outcome.SUCCEEDED
    assert runs.get(tenant_b.id) is Outcome.RETRY
    for batch in control.received:
        assert {str(item["tenant_id"]) for item in batch.items} == {str(batch.tenant_id)}


async def test_reaped_deliveries_are_not_completed_by_the_old_worker(
    db: Database, dispatcher: UplinkDispatcher, db_router: DbRouter, tenant_a: SeedTenant, control: ControlPlane
) -> None:
    """بخشی از دسته هنوز مال این کارگر است: فقط همان‌ها `done` می‌شوند."""
    await publish(tenant_a, "یک", "دو")

    def steal_one() -> None:
        with db.admin() as conn:
            conn.execute("SET LOCAL session_replication_role = replica")
            conn.execute(
                "UPDATE core.outbox_delivery SET lease_owner = 'other' WHERE event_seq ="
                " (SELECT max(event_seq) FROM core.outbox_delivery WHERE subscriber = 'uplink')"
            )

    control.after = steal_one
    [run] = await dispatcher.run_once()
    assert (run.outcome, len(run.done)) == (Outcome.SUCCEEDED, 1)
    assert sorted(s for s, _ in states(db).values()) == ["done", "running"]
    assert await JobStore(db_router.dispatcher).reap() == 0
