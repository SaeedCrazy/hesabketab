"""گرفتن سندهای صفحهٔ کنترل از پوشه (INV-TEN-10): ترتیب، جدا بودن خطاها و بی‌اثر بودن تکرار."""

from __future__ import annotations

import json
import os
from base64 import b64encode
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs
from tests.support.database import Database
from tests.support.runtime import rows
from tests.support.signing import KeyPair, Online
from tests.support.tenancy import ControlDesk, MemoryKeyrings, wired
from tests.support.tenants import SeedTenant

from hesabketab.core.api.export import ExportService
from hesabketab.core.api.tenancy_routes import RoutingStore
from hesabketab.core.api.tenancy_state import ControlDocuments, DesiredStateApplier, TenantProvisioningService
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.jobs.store import JobStore
from hesabketab.kernel.security.signing import Keyring, SigningPurpose
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.time.clock import SystemClock
from hesabketab.platform.api.control_min import ControlFolder
from hesabketab.platform_link.api.sync import PlatformSync, SyncReport
from hesabketab.platform_link.infra.control_inbox import FolderControlSource
from hesabketab.platform_link.jobs.sync import TASK, platform_sync_task

pytestmark = [pytest.mark.db, pytest.mark.inv("INV-TEN-10")]


@pytest.fixture(autouse=True)
def _process(db_router: DbRouter) -> Iterator[None]:
    with wired():
        yield


class ShiftedClock:
    """ساعت سلول که از ساعت درست جلو یا عقب است؛ زمان سندها را خود آزمون از ساعت درست می‌گذارد."""

    def __init__(self) -> None:
        self._offset = timedelta(0)

    def now(self) -> datetime:
        return SystemClock().now() + self._offset

    def advance(self, by: timedelta) -> None:
        self._offset += by


@dataclass
class Channel:
    """صفحهٔ کنترل در یک پوشه می‌نویسد و سلول همان پوشه را می‌خواند."""

    root: Path
    desk: ControlDesk = field(default_factory=ControlDesk)

    def __post_init__(self) -> None:
        self.folder = ControlFolder(self.root / "inbox")
        self.clock = ShiftedClock()
        self.keyrings = MemoryKeyrings(self.desk.authority.keyring())
        documents = ControlDocuments(self.keyrings, self.clock)
        self.store = RoutingStore(self.root / "routing.json", documents, cell_id="local")
        self.sync = PlatformSync(
            source=FolderControlSource(self.folder.root),
            documents=documents,
            provisioning=TenantProvisioningService(),
            applier=DesiredStateApplier(documents, clock=self.clock),
            exports=ExportService(clock=self.clock),
            routing=self.store,
        )

    def order(self, **changes: Any) -> tuple[UUID, str]:
        command = self.desk.command(**changes)
        self.folder.add_command(str(command.command_id), self.desk.sign(command))
        return command.tenant_id, command.slug

    def export(self, tenant: SeedTenant, purpose: str = "move_placement") -> UUID:
        command = self.desk.export_command(tenant.id, purpose)
        self.folder.add_command(str(command.command_id), self.desk.sign(command))
        return command.command_id

    def state(self, tenant_id: UUID, slug: str, version: int = 1, **changes: Any) -> None:
        self.folder.add_state(slug, self.desk.sign(self.desk.state(tenant_id, slug, version, **changes)))

    def route(self, tenants: dict[str, UUID], version: int = 1, **changes: Any) -> None:
        self.folder.replace_routing(self.desk.sign(self.desk.routing(tenants, version, **changes)))

    async def pull(self) -> dict[str, int]:
        return dict((await self.sync.pull()).as_detail())


@pytest.fixture
def channel(tmp_path: Path) -> Channel:
    return Channel(tmp_path)


def _bundle(keyring: Keyring) -> bytes:
    """پروندهٔ keyring همان‌طور که کنار سندها می‌آید."""
    parts = {"keyring": keyring.document, "signatures": keyring.signatures}
    return json.dumps({name: b64encode(part).decode() for name, part in parts.items()}).encode()


def status(db: Database, tenant_id: UUID) -> tuple[str, int | None] | None:
    sql = (
        "SELECT t.status, s.version FROM core.tenant t LEFT JOIN core.tenant_desired_state s ON s.tenant_id = t.id"
        " WHERE t.id = %s"
    )
    found = rows(db, sql, tenant_id)
    return (found[0]["status"], found[0]["version"]) if found else None


async def test_a_new_business_is_ready_after_one_pull(db: Database, channel: Channel) -> None:
    """فرمان پیش از حالت می‌آید؛ یک دور برای ساختن، باز کردن و مسیریابی بس است."""
    tenant, slug = channel.order()
    channel.state(tenant, slug)
    channel.route({slug: tenant})
    assert await channel.pull() == {
        "routing_version": 1, "applied": 1, "provisioned": 1, "exports": 0, "waiting": 0, "refused": 0,
    }  # fmt: skip
    assert status(db, tenant) == ("active", 1)
    assert set(channel.store.verify((channel.root / "routing.json").read_bytes()).entries) == {slug}
    assert await channel.pull() == {
        "routing_version": 1, "applied": 0, "provisioned": 0, "exports": 0, "waiting": 0, "refused": 0,
    }  # fmt: skip
    assert len(rows(db, "SELECT 1 FROM core.company WHERE tenant_id = %s", tenant)) == 1


async def test_a_state_that_arrives_first_waits_for_the_business(db: Database, channel: Channel) -> None:
    command = channel.desk.command()
    channel.state(command.tenant_id, command.slug)
    assert (await channel.pull())["waiting"] == 1
    assert status(db, command.tenant_id) is None
    channel.folder.add_command(str(command.command_id), channel.desk.sign(command))
    report = await channel.pull()
    assert (report["provisioned"], report["applied"], report["waiting"]) == (1, 1, 0)
    assert status(db, command.tenant_id) == ("active", 1)


async def test_one_bad_document_does_not_hold_the_others(db: Database, channel: Channel, tenant_a: SeedTenant) -> None:
    good, slug = channel.order()
    channel.state(good, slug)
    stranger = ControlDesk()
    forged = stranger.sign(stranger.state(tenant_a.id, tenant_a.ref.slug, 1, status="suspended"))
    channel.folder.add_state(tenant_a.ref.slug, forged)
    folder = channel.folder.root
    (folder / "commands" / "0.json").write_bytes(b"\x00 not json")
    (folder / "routing.json").write_text("{}")
    with capture_logs() as logs:
        report = await channel.pull()
    assert report == {"applied": 1, "provisioned": 1, "exports": 0, "waiting": 0, "refused": 3}
    assert status(db, good) == ("active", 1)
    assert status(db, tenant_a.id) == ("active", None)  # سند جعلی هیچ اثری ندارد
    refusals = {entry["document"]: entry["reason"] for entry in logs if entry["event"] == "control_document_refused"}
    assert refusals.keys() == {"commands/0.json", f"states/{tenant_a.ref.slug}.00000001.json", "routing.json"}
    assert not any(forged.body in str(entry) for entry in logs)
    with capture_logs() as logs:
        again = await channel.pull()
    # سند نادرست تا عوض نشود دوباره سنجیده نمی‌شود، ولی تا در کانال است شمرده می‌شود؛ نمای مسیریابی هر دور خبر می‌دهد
    assert again == {"applied": 0, "provisioned": 0, "exports": 0, "waiting": 0, "refused": 3}
    assert [e["document"] for e in logs if e["event"] == "control_document_refused"] == ["routing.json"]


@pytest.mark.inv("INV-OPS-13")
async def test_the_order_to_move_out_comes_before_the_fence(
    db: Database, channel: Channel, tenant_a: SeedTenant
) -> None:
    """فرمان و سند `exporting` در یک دور: نخست کار به صف می‌رود و بعد حصار بسته می‌شود؛ برعکسش هرگز صادر نمی‌شد."""
    command = channel.desk.export_command(tenant_a.id, "move_placement")
    channel.folder.add_command(str(command.command_id), channel.desk.sign(command))
    channel.state(tenant_a.id, tenant_a.ref.slug, status="exporting")
    report = await channel.pull()
    assert (report["exports"], report["applied"], report["refused"]) == (1, 1, 0)
    assert status(db, tenant_a.id) == ("exporting", 1)
    [row] = rows(db, "SELECT * FROM core.tenant_export WHERE tenant_id = %s", tenant_a.id)
    assert (row["id"], row["status"], row["purpose"]) == (command.command_id, "queued", "move_placement")
    assert (row["requested_by"], row["requested_by_staff_id"]) == (None, command.requested_by_staff_id)
    assert (await channel.pull())["exports"] == 0


async def test_only_the_last_state_of_a_business_is_applied(
    db: Database, channel: Channel, tenant_a: SeedTenant
) -> None:
    for version, name in ((9, "suspended"), (10, "read_only"), (11, "active")):
        channel.state(tenant_a.id, tenant_a.ref.slug, version, status=name)
    assert (await channel.pull())["applied"] == 1
    assert status(db, tenant_a.id) == ("active", 11)
    events = rows(
        db, "SELECT 1 FROM core.outbox_event WHERE tenant_id = %s AND event_type LIKE '%%desired_state%%'", tenant_a.id
    )
    assert len(events) == 1


@pytest.mark.inv("INV-OPS-13")
async def test_the_fence_waits_for_an_order_that_failed_for_a_moment(
    db: Database, channel: Channel, tenant_a: SeedTenant, tenant_b: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """یک قطعی گذرا در ثبت فرمان نباید آن را برای همیشه پشت حصار `exporting` بگذارد؛ کسب‌وکار دیگر هم منتظر نمی‌ماند."""
    command = channel.export(tenant_a)
    channel.state(tenant_a.id, tenant_a.ref.slug, 1, flags={"new_reports": True})
    channel.state(tenant_a.id, tenant_a.ref.slug, 2, status="exporting")
    channel.state(tenant_b.id, tenant_b.ref.slug, status="exporting")

    async def broken(*_: Any) -> bool:
        raise ConnectionResetError("connection reset by peer")

    with monkeypatch.context() as patch:
        patch.setattr(ExportService, "order", broken)
        report = await channel.pull()
    assert (report["exports"], report["applied"], report["waiting"], report["refused"]) == (0, 2, 2, 0)
    assert status(db, tenant_a.id) == ("active", 1)  # سند پیش از آن که راه را نمی‌بندد نشسته است
    assert status(db, tenant_b.id) == ("exporting", 1)
    report = await channel.pull()
    assert (report["exports"], report["applied"], report["waiting"], report["refused"]) == (1, 1, 0, 0)
    assert status(db, tenant_a.id) == ("exporting", 2)
    [row] = rows(db, "SELECT id, status FROM core.tenant_export WHERE tenant_id = %s", tenant_a.id)
    assert row == {"id": command, "status": "queued"}


@pytest.mark.inv("INV-OPS-13")
async def test_an_order_that_comes_after_the_fence_is_not_lost(
    db: Database, channel: Channel, tenant_a: SeedTenant
) -> None:
    """فرمان دیررس تا باز شدن کسب‌وکار یا پایان مهلتش می‌ماند و خودش جلوی سند بازکننده را نمی‌گیرد."""
    channel.state(tenant_a.id, tenant_a.ref.slug, 1, status="exporting")
    await channel.pull()
    late = channel.export(tenant_a, "backup")
    for _ in range(2):
        report = await channel.pull()
        assert (report["exports"], report["waiting"], report["refused"]) == (0, 1, 0)
    channel.state(tenant_a.id, tenant_a.ref.slug, 2, status="active")
    report = await channel.pull()
    assert (report["applied"], report["waiting"]) == (1, 1)
    assert (await channel.pull())["exports"] == 1
    assert rows(db, "SELECT id FROM core.tenant_export WHERE tenant_id = %s", tenant_a.id) == [{"id": late}]

    channel.state(tenant_a.id, tenant_a.ref.slug, 3, status="exporting")
    await channel.pull()
    channel.export(tenant_a, "backup")
    assert (await channel.pull())["waiting"] == 1
    channel.clock.advance(timedelta(days=2))
    for _ in range(2):  # مهلتش گذشت: دیگر منتظر نیست و تا در کانال است هشدار است
        report = await channel.pull()
        assert (report["waiting"], report["refused"]) == (0, 1)


async def test_an_order_that_cannot_be_read_holds_only_the_fence(
    db: Database, channel: Channel, tenant_a: SeedTenant, tenant_b: SeedTenant
) -> None:
    """معلوم نیست فرمان ناخوانا مال کدام کسب‌وکار است؛ جابه‌جایی صبر می‌کند و تعلیق نه."""
    (channel.folder.root / "commands" / "x.json").mkdir(parents=True)
    channel.state(tenant_a.id, tenant_a.ref.slug, status="exporting")
    channel.state(tenant_b.id, tenant_b.ref.slug, status="suspended")
    report = await channel.pull()
    assert (report["applied"], report["waiting"]) == (1, 2)
    assert status(db, tenant_a.id) == ("active", None)
    assert status(db, tenant_b.id) == ("suspended", 1)


async def test_a_scheduled_state_does_not_hide_the_one_in_force(
    db: Database, channel: Channel, tenant_a: SeedTenant
) -> None:
    later = channel.clock.now() + timedelta(days=10)
    channel.state(tenant_a.id, tenant_a.ref.slug, 1, status="read_only")
    channel.state(tenant_a.id, tenant_a.ref.slug, 2, status="suspended", effective_at=later)
    channel.state(tenant_a.id, tenant_a.ref.slug, 3, status="active", effective_at=later + timedelta(days=1))
    report = await channel.pull()
    assert (report["applied"], report["waiting"], report["refused"]) == (1, 2, 0)
    assert status(db, tenant_a.id) == ("read_only", 1)
    channel.clock.advance(timedelta(days=10))
    assert (await channel.pull())["applied"] == 1
    assert status(db, tenant_a.id) == ("suspended", 2)
    channel.clock.advance(timedelta(days=1))
    assert (await channel.pull())["applied"] == 1
    assert status(db, tenant_a.id) == ("active", 3)


@pytest.mark.inv("INV-TEN-12")
async def test_a_document_that_comes_before_its_key_is_judged_again(
    db: Database, channel: Channel, tenant_a: SeedTenant
) -> None:
    """چرخش کلید: سند و فرمان با کلید تازه زودتر از keyring رسیده‌اند. با رسیدن keyring همان‌ها پذیرفته می‌شوند."""
    authority, folder = channel.desk.authority, channel.folder.root
    authority.online[SigningPurpose.CONTROL] = Online("control-2026-b", SigningPurpose.CONTROL, KeyPair())
    command = channel.export(tenant_a, "backup")
    channel.state(tenant_a.id, tenant_a.ref.slug, status="read_only")
    for _ in range(2):
        assert (await channel.pull())["refused"] == 2
    assert status(db, tenant_a.id) == ("active", None)
    (folder / "keyring.json").write_bytes(_bundle(authority.keyring(2)))
    report = await channel.pull()
    assert (report["exports"], report["applied"], report["refused"]) == (1, 1, 0)
    assert status(db, tenant_a.id) == ("read_only", 1)
    assert rows(db, "SELECT id FROM core.tenant_export WHERE tenant_id = %s", tenant_a.id) == [{"id": command}]


@pytest.mark.inv("INV-TEN-12")
async def test_a_slow_clock_only_delays_a_document(db: Database, channel: Channel, tenant_a: SeedTenant) -> None:
    channel.clock.advance(timedelta(minutes=-15))
    channel.state(tenant_a.id, tenant_a.ref.slug, status="suspended")
    for _ in range(2):
        report = await channel.pull()
        assert (report["waiting"], report["refused"]) == (1, 0)
    channel.clock.advance(timedelta(minutes=15))
    assert (await channel.pull())["applied"] == 1
    assert status(db, tenant_a.id) == ("suspended", 1)


@pytest.mark.inv("INV-TEN-12")
async def test_a_junk_file_with_a_high_version_hides_nothing(
    db: Database, channel: Channel, tenant_a: SeedTenant
) -> None:
    """هر نویسندهٔ پوشه می‌تواند پروندهٔ `99999999` بگذارد؛ تعلیق واقعی باز هم می‌نشیند و پرونده هر دور گزارش می‌شود."""
    slug, states = tenant_a.ref.slug, channel.folder.root / "states"
    channel.state(tenant_a.id, slug)
    assert (await channel.pull())["applied"] == 1
    (states / f"{slug}.99999999.json").write_bytes(b"junk")
    stranger = ControlDesk()
    forged = stranger.sign(stranger.state(tenant_a.id, slug, 99999998, status="archived"))
    (states / f"{slug}.99999998.json").write_text(forged.model_dump_json())
    channel.state(tenant_a.id, slug, 2, status="suspended")
    report = await channel.pull()
    assert (report["applied"], report["refused"]) == (1, 2)
    assert status(db, tenant_a.id) == ("suspended", 2)
    assert (await channel.pull())["refused"] == 2


async def test_an_unreadable_place_holds_only_itself(
    db: Database, channel: Channel, tenant_a: SeedTenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    """مسیریابی یا keyring ناخوانا نباید تعلیقی را که در راه است نگه دارد."""
    slug, folder = tenant_a.ref.slug, channel.folder.root
    (folder / "routing.json").mkdir(parents=True)
    (folder / "keyring.json").mkdir()
    channel.state(tenant_a.id, slug, status="suspended")
    with capture_logs() as logs:
        report = await channel.pull()
    assert (report["applied"], report["waiting"], report["refused"]) == (1, 2, 0)
    assert status(db, tenant_a.id) == ("suspended", 1)
    failed = {e["document"]: e["error"] for e in logs if e["event"] == "control_document_failed"}
    assert failed == {"routing.json": "IsADirectoryError", "keyring.json": "IsADirectoryError"}

    def locked(_: FolderControlSource) -> Any:
        raise PermissionError(13, "Permission denied")

    channel.state(tenant_a.id, slug, 2, status="active")
    for place in ("keyring", "routing", "commands"):
        monkeypatch.setattr(FolderControlSource, place, locked)
    report = await channel.pull()
    assert (report["applied"], report["waiting"]) == (1, 3)
    assert status(db, tenant_a.id) == ("active", 2)
    monkeypatch.setattr(FolderControlSource, "states", locked)
    assert (await channel.pull())["waiting"] == 4


async def test_a_failed_step_is_tried_again_in_the_next_pull(
    db: Database, channel: Channel, monkeypatch: pytest.MonkeyPatch
) -> None:
    """قطع پایگاه داده یا گام یک ماژول «نادرست بودن سند» نیست."""
    tenant, _ = channel.order()
    other, _ = channel.order()
    original = TenantProvisioningService.handle

    async def broken(self: TenantProvisioningService, cmd: Any) -> Any:
        if cmd.tenant_id == tenant:
            raise RuntimeError("module step")
        return await original(self, cmd)

    with monkeypatch.context() as patch:
        patch.setattr(TenantProvisioningService, "handle", broken)
        report = await channel.pull()
    assert (report["provisioned"], report["waiting"]) == (1, 1)
    assert status(db, tenant) is None
    assert (await channel.pull())["provisioned"] == 1
    assert status(db, tenant) is not None
    assert status(db, other) is not None


async def test_an_older_routing_snapshot_changes_nothing(channel: Channel, tenant_a: SeedTenant) -> None:
    channel.route({tenant_a.ref.slug: tenant_a.id}, 5)
    assert (await channel.pull())["routing_version"] == 5
    before = (channel.root / "routing.json").read_bytes()
    channel.route({}, 4)
    assert (await channel.pull())["routing_version"] == 5
    assert (channel.root / "routing.json").read_bytes() == before
    channel.route({}, 5)  # همان نسخه با محتوای دیگر
    report = await channel.pull()
    assert (report["refused"], "routing_version" in report) == (1, False)
    assert (channel.root / "routing.json").read_bytes() == before


async def test_the_same_snapshot_confirms_that_it_is_fresh(channel: Channel, tenant_a: SeedTenant) -> None:
    channel.route({tenant_a.ref.slug: tenant_a.id})
    await channel.pull()
    file = channel.root / "routing.json"
    old = file.stat().st_mtime - timedelta(hours=1).total_seconds()
    os.utime(file, (old, old))
    await channel.pull()
    assert file.stat().st_mtime > old + 3000


async def test_the_task_of_the_scheduler(
    app_settings: Settings, db_router: DbRouter, tmp_path: Path, channel: Channel
) -> None:
    """بی صندوق کنترل کار هست و همین را می‌گوید؛ با صندوقی که keyring ندارد هیچ سندی پذیرفته نیست."""
    store = JobStore(db_router.dispatcher)
    idle = platform_sync_task(app_settings)
    assert (idle.name, idle.every) == (TASK, timedelta(seconds=30))
    assert await idle.run(store) == {"source": "none"}
    channel.order()
    settings = app_settings.model_copy(
        update={
            "control": app_settings.control.model_copy(update={"inbox": channel.folder.root}),
            "signing": app_settings.signing.model_copy(update={"keyring_file": tmp_path / "missing.json"}),
        }
    )
    assert await platform_sync_task(settings).run(store) == {
        "applied": 0, "provisioned": 0, "exports": 0, "waiting": 0, "refused": 1,
    }  # fmt: skip


def test_a_document_longer_than_the_limit_is_cut_and_refused(tmp_path: Path) -> None:
    folder = tmp_path / "commands"
    folder.mkdir()
    (folder / "big.json").write_bytes(b" " * (1024 * 1024 + 10))
    source = FolderControlSource(tmp_path)
    (item,) = source.commands()
    assert len(source.read(item)) == 1024 * 1024 + 1


def test_the_report_leaves_out_what_did_not_happen() -> None:
    assert "routing_version" not in SyncReport().as_detail()
