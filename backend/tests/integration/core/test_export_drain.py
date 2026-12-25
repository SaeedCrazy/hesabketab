"""صدور برای جابه‌جایی و بستن حساب (INV-EXP-04، INV-OPS-13): هیچ نوشتهٔ commitشده‌ای بیرون از بسته نمی‌ماند."""

from __future__ import annotations

import asyncio
import gzip
import hashlib
import json
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from sqlalchemy import text
from tests.support.attachments import PDF, once
from tests.support.database import Database
from tests.support.exporting import Installation, after_the_snapshot
from tests.support.runtime import Bench, bench, job_row, make_due, rows
from tests.support.tenancy import ControlDesk, wired
from tests.support.tenants import SeedTenant, ctx_for, set_status

from hesabketab.core.api import export_package
from hesabketab.core.api.attachments import AttachmentService
from hesabketab.core.api.export import ExportIn, ExportService
from hesabketab.core.api.export_run import export_to_file, fetch_to_file
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.core.jobs.export import EXPORT_BUILD
from hesabketab.kernel.context import TenantStatus, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.security.signing import Refusal, UntrustedDocumentError

pytestmark = [pytest.mark.db, pytest.mark.fresh_db, pytest.mark.inv("INV-EXP-04"), pytest.mark.inv("INV-OPS-13")]
OPEN, SHUT = TenantStatus.ACTIVE, TenantStatus.EXPORTING


@pytest.fixture(autouse=True)
def _process(db_router: DbRouter) -> Iterator[None]:
    with wired():
        yield


@pytest.fixture
def factory(db: Database, db_router: DbRouter) -> Bench:
    return bench(db, db_router, EXPORT_BUILD)


async def ordered(tenant: SeedTenant, purpose: str = "move_placement", **changes: Any) -> UUID:
    command = ControlDesk.export_command(tenant.id, purpose, **changes)
    assert await ExportService().order(command)
    assert not await ExportService().order(command)  # تکرار فرمان کار دوم نمی‌سازد
    return command.command_id


def export_row(db: Database, export_id: UUID) -> dict[str, Any]:
    [row] = rows(db, "SELECT * FROM core.tenant_export WHERE id = %s", export_id)
    return row


def job_of(db: Database, export_id: UUID) -> UUID:
    [row] = rows(db, "SELECT id FROM core.job WHERE dedupe_key = %s", str(export_id))
    return UUID(str(row["id"]))


async def stored(db: Database, tenant: SeedTenant, export_id: UUID) -> zipfile.ZipFile:
    row = export_row(db, export_id)
    vault, blob = service_runtime().export_vault, b""
    async for part in vault.open(
        row["object_key"], row["encryption_key_ref"], tenant_id=tenant.id, attachment_id=export_id
    ):
        blob += part
    return zipfile.ZipFile(BytesIO(blob))


def names_of(package: zipfile.ZipFile, table: str) -> set[str]:
    raw = gzip.decompress(package.read(f"data/{table}.jsonl.gz"))
    return {json.loads(line)["name"] for line in raw.splitlines()}


async def test_a_write_that_began_before_is_in_the_package_and_a_later_one_is_refused(
    home: Installation, tenant_a: SeedTenant, factory: Bench
) -> None:
    """نویسنده پیش از `exporting` آغاز و پس از آن commit می‌کند. صدور صبر می‌کند و همان نوشته در بسته است."""
    async with home.serving():
        export_id = await ordered(tenant_a)
        began, finish = asyncio.Event(), asyncio.Event()

        async def slow_writer() -> None:
            async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
                await uow.session.execute(text("UPDATE core.branch SET name = 'شعبهٔ آخر'"))
                began.set()
                await finish.wait()

        writer = asyncio.create_task(slow_writer())
        try:
            await began.wait()
            set_status(home.db, tenant_a, SHUT)
            build = asyncio.create_task(factory.work())
            await asyncio.sleep(1)
            assert not build.done()  # منتظر نویسنده است
            assert export_row(home.db, export_id)["status"] == "queued"
        finally:
            finish.set()
            await writer
        await build
        with pytest.raises(ProblemError) as error:
            async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:  # نمای کهنه: هنوز `active`
                await uow.session.execute(text("UPDATE core.branch SET name = 'دیر رسیده'"))
        assert error.value.code is ErrorCode.TENANT_READ_ONLY
        assert export_row(home.db, export_id)["status"] == "completed"
        assert names_of(await stored(home.db, tenant_a, export_id), "core.branch") == {"شعبهٔ آخر"}


async def test_the_job_waits_for_the_state_exporting(home: Installation, tenant_a: SeedTenant, factory: Bench) -> None:
    """فرمان پیش از سند حالت می‌رسد، چون پس از بسته شدن حصار دیگر کاری به صف نمی‌رود."""
    async with home.serving():
        export_id = await ordered(tenant_a, "offboarding")
        job_id = job_of(home.db, export_id)
        for _ in range(EXPORT_BUILD.max_attempts + 2):  # سند حالت ساعت‌ها دیر می‌رسد
            make_due(home.db, job_id)
            await factory.work()
        job = job_row(home.db, job_id)
        assert (job["status"], job["attempts"]) == ("queued", 0)
        assert job["last_error"]["code"] == ErrorCode.EXPORT_WRONG_STATE.value
        assert job["run_after"] - job["updated_at"] <= timedelta(minutes=1)
        set_status(home.db, tenant_a, SHUT)
        make_due(home.db, job_id)
        await factory.work()
        row = export_row(home.db, export_id)
        assert (row["status"], row["error"]) == ("completed", None)
        chain = rows(home.db, "SELECT max(seq) AS n FROM core.audit_log WHERE tenant_id = %s", tenant_a.id)[0]["n"]
        [head] = row["manifest"]["control_totals"]["core.audit_heads"]
        assert head["last_seq"] == str(chain)  # زنجیرهٔ ممیزی پس از snapshot جلو نرفته است
        with pytest.raises(ProblemError) as error:
            await ExportService().order(ControlDesk.export_command(tenant_a.id, "offboarding"))
        assert error.value.code is ErrorCode.TENANT_READ_ONLY


async def test_a_command_waits_no_longer_than_it_is_valid(
    home: Installation, tenant_a: SeedTenant, factory: Bench
) -> None:
    async with home.serving():
        export_id = await ordered(tenant_a, "offboarding")
        job_id = job_of(home.db, export_id)
        with home.db.admin() as conn:
            conn.execute("SET LOCAL session_replication_role = replica")
            conn.execute(
                "UPDATE core.job SET payload = payload || jsonb_build_object('wait_until', now() - interval '1 second')"
                " WHERE id = %s",
                (job_id,),
            )
        await factory.work()
        row = export_row(home.db, export_id)
        assert (row["status"], row["error"]) == ("failed", {"code": ErrorCode.EXPORT_WRONG_STATE.value})
        assert job_row(home.db, job_id)["status"] == "succeeded"
        assert await ExportService().order(ControlDesk.export_command(tenant_a.id, "offboarding"))  # فرمان تازه


def blocker(db: Database, tenant: SeedTenant, *, released: bool = False) -> None:
    with db.admin() as conn:
        if released:
            conn.execute("UPDATE core.export_blocker SET released_at = now() WHERE tenant_id = %s", (tenant.id,))
        else:
            conn.execute(
                "INSERT INTO core.export_blocker (tenant_id, module, reason_code)"
                " VALUES (%s, 'migration', 'migration.commit')",
                (tenant.id,),
            )


@pytest.mark.inv("INV-EXP-03")
@pytest.mark.parametrize("by", ["the platform", "the owner"])
async def test_a_blocker_after_the_order_holds_the_build(
    by: str, home: Installation, tenant_a: SeedTenant, factory: Bench, tmp_path: Path
) -> None:
    """مانع درست پس از درخواست گذاشته می‌شود؛ تریگر درخواست آن را ندیده و خود کار باید ببیند."""
    async with home.serving():
        if by == "the owner":
            async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
                export_id = (await ExportService().request(uow, ExportIn())).id
        else:
            export_id = await ordered(tenant_a, "backup")
        blocker(home.db, tenant_a)
        await factory.work()
        job_id = job_of(home.db, export_id)
        job, row = job_row(home.db, job_id), export_row(home.db, export_id)
        assert (job["status"], job["last_error"]["code"]) == ("queued", ErrorCode.EXPORT_BLOCKED.value)
        assert (row["status"], row["object_key"], home.objects(tenant_a.id)) == ("queued", None, [])
        with pytest.raises(ProblemError) as error:
            await export_to_file(tenant_a.ref.slug, tmp_path / "x.hkx", purpose="backup", recipient=None)
        assert error.value.code is ErrorCode.EXPORT_BLOCKED
        assert not (tmp_path / "x.hkx").exists()
        blocker(home.db, tenant_a, released=True)
        make_due(home.db, job_id)
        await factory.work()
        assert export_row(home.db, export_id)["status"] == "completed"
        await export_to_file(tenant_a.ref.slug, tmp_path / "x.hkx", purpose="backup", recipient=None)


async def test_a_file_that_is_deleted_during_the_build_is_only_a_retry(
    home: Installation, tenant_a: SeedTenant, factory: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with home.serving():
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
            extra = await AttachmentService().upload(uow, stream=once(PDF), file_name="extra.pdf")

        async def delete() -> None:
            async with unit_of_work(ctx_for(tenant_a.owner), TxMode.WRITE) as uow:
                await AttachmentService().delete(uow, extra.id, extra.row_version)

        after_the_snapshot(monkeypatch, delete)
        export_id = await ordered(tenant_a, "backup")
        await factory.work()
        job = job_row(home.db, job_of(home.db, export_id))
        assert (job["status"], job["last_error"]["code"]) == ("queued", ErrorCode.EXPORT_SOURCE_CHANGED.value)
        assert export_row(home.db, export_id)["status"] == "running"
        make_due(home.db, job["id"])
        await factory.work()
        assert export_row(home.db, export_id)["status"] == "completed"


async def test_a_package_is_thrown_away_when_writing_was_open_in_between(
    home: Installation, tenant_a: SeedTenant, factory: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = export_package.HkxExporter.export

    async def interrupted(self: Any, *args: Any, **options: Any) -> Any:
        built = await original(self, *args, **options)
        set_status(home.db, tenant_a, OPEN)
        set_status(home.db, tenant_a, SHUT)
        return built

    async with home.serving():
        export_id = await ordered(tenant_a)
        set_status(home.db, tenant_a, SHUT)
        monkeypatch.setattr(export_package.HkxExporter, "export", interrupted)
        await factory.work()
        row = export_row(home.db, export_id)
        assert (row["status"], row["error"]) == ("failed", {"code": ErrorCode.EXPORT_WRONG_STATE.value})
        assert row["object_key"] is None
        assert home.objects(tenant_a.id) == []


@pytest.mark.parametrize("status", [TenantStatus.READ_ONLY, TenantStatus.SUSPENDED])
async def test_a_business_that_may_only_read_can_still_leave(
    status: TenantStatus, home: Installation, tenant_a: SeedTenant, factory: Bench
) -> None:
    set_status(home.db, tenant_a, status)
    async with home.serving():
        backup = await ordered(tenant_a, "backup")
        await factory.work()
        assert export_row(home.db, backup)["status"] == "completed"
        leaving = await ordered(tenant_a, "offboarding")
        set_status(home.db, tenant_a, SHUT)
        await factory.work()
        assert export_row(home.db, leaving)["status"] == "completed"


async def test_a_command_that_is_not_for_here_or_too_late_is_refused(home: Installation, tenant_a: SeedTenant) -> None:
    desk = ControlDesk()
    now = desk.export_command(tenant_a.id).issued_at
    wrong = [
        (desk.export_command(tenant_a.id, cell_id="cell-other"), Refusal.WRONG_TARGET),
        (desk.export_command(tenant_a.id, "offboarding", drain=False), Refusal.MALFORMED),
        (desk.export_command(tenant_a.id, "backup", drain=True), Refusal.MALFORMED),
        (desk.export_command(tenant_a.id, issued_at=now.replace(year=2020), expires_at=now), Refusal.EXPIRED),
    ]
    async with home.serving():
        for command, reason in wrong:
            with pytest.raises(UntrustedDocumentError) as error:
                await ExportService().order(command)
            assert error.value.reason is reason
    assert rows(home.db, "SELECT 1 FROM core.tenant_export") == []


@pytest.mark.inv("INV-EXP-01")
async def test_a_package_with_secrets_is_only_for_its_recipient(
    home: Installation, tenant_a: SeedTenant, factory: Bench
) -> None:
    key = X25519PrivateKey.generate()
    async with home.serving():
        export_id = await ordered(tenant_a, "backup", recipient_public_key=key.public_key().public_bytes_raw().hex())
        await factory.work()
        row = export_row(home.db, export_id)
        assert row["include_secrets"]
        assert row["recipient_key_fingerprint"] == row["manifest"]["secrets"]["recipient_fingerprint"]
        package = await stored(home.db, tenant_a, export_id)
        assert "secrets.enc" in package.namelist()
        async with unit_of_work(ctx_for(tenant_a.owner), TxMode.READ) as uow:
            with pytest.raises(ProblemError) as error:
                await ExportService().open(uow, export_id)
        assert error.value.code is ErrorCode.EXPORT_NOT_AVAILABLE


@pytest.mark.inv("INV-EXP-01")
async def test_the_operator_takes_a_package_that_the_api_never_gives(
    home: Installation, tenant_a: SeedTenant, factory: Bench, tmp_path: Path
) -> None:
    """بسته‌ای که رازها را برای گیرنده دارد فقط از خود سرور برداشته می‌شود و برداشتنش در ممیزی است."""
    key = X25519PrivateKey.generate().public_key().public_bytes_raw().hex()
    async with home.serving():
        export_id = await ordered(tenant_a, "backup", recipient_public_key=key)
        with pytest.raises(ProblemError) as error:
            await fetch_to_file(tenant_a.ref.slug, export_id, tmp_path / "early.hkx")
        assert error.value.code is ErrorCode.EXPORT_NOT_AVAILABLE
        await factory.work()
        path = tmp_path / "a.hkx"
        await fetch_to_file(tenant_a.ref.slug, export_id, path)
        blob = await asyncio.to_thread(path.read_bytes)
        assert hashlib.sha256(blob).digest() == export_row(home.db, export_id)["sha256"]
        trail = "SELECT actor_kind, details::jsonb AS details FROM core.audit_log WHERE action LIKE '%%.downloaded'"
        assert rows(home.db, trail) == [{"actor_kind": "system", "details": {"by": "operator"}}]
        with pytest.raises(FileExistsError):
            await fetch_to_file(tenant_a.ref.slug, export_id, path)
        assert await asyncio.to_thread(path.read_bytes) == blob


async def test_taking_the_package_of_a_closed_business_writes_nothing_after_it(
    home: Installation, tenant_a: SeedTenant, factory: Bench, tmp_path: Path
) -> None:
    async with home.serving():
        export_id = await ordered(tenant_a, "offboarding")
        set_status(home.db, tenant_a, SHUT)
        await factory.work()
        count = "SELECT count(*) AS n FROM core.audit_log WHERE tenant_id = %s"
        before = rows(home.db, count, tenant_a.id)
        await fetch_to_file(tenant_a.ref.slug, export_id, tmp_path / "a.hkx")
        assert rows(home.db, count, tenant_a.id) == before
