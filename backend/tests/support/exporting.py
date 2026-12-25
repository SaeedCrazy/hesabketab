"""بستهٔ `.hkx` آزمون: کسب‌وکاری که در هر جدول core چیزی دارد، دو نصب با دو کلید و مقایسهٔ ردیف‌به‌ردیف دو پایگاه داده."""

from __future__ import annotations

import base64
import gzip
import json
import secrets
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from tests.support.approvals import approver_role, holder, make_policy, owned_documents, step, subject, submit
from tests.support.attachments import PDF, PNG, file_settings, once
from tests.support.audit import act, read_chain, sql_problems
from tests.support.custom_fields import add_field, add_party, field_def
from tests.support.database import Database
from tests.support.identity import Person, person
from tests.support.notifications import offer_sms, serving_with, using_services
from tests.support.numbering import INVOICE, add_device, device_spec, ensure, series_spec
from tests.support.signing import Authority
from tests.support.tenants import SeedTenant, ctx_for, open_support_session

from hesabketab.contracts.control import ExportPurpose
from hesabketab.core.api import export_package
from hesabketab.core.api.attachments import AttachmentService
from hesabketab.core.api.export_import import HkxImporter, HkxPackage, ImportResult
from hesabketab.core.api.export_package import ExportedPackage, ExportOrder, HkxExporter, PackageRecipient
from hesabketab.core.api.notifications import NotificationService, Recipient, ResourceRef
from hesabketab.core.api.numbering import NumberingService
from hesabketab.core.api.webhooks import WebhookEndpointIn, WebhookService
from hesabketab.core.infra.export_files import FileTarget, export_signer
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.core.jobs.tenancy import ensure_core_schedules
from hesabketab.kernel.context import TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.uow import configure_db_router, unit_of_work
from hesabketab.kernel.ids import uuid7
from hesabketab.kernel.security.hksb import HksbWriter
from hesabketab.kernel.security.keys import KeyPurpose, SealAad
from hesabketab.kernel.security.signers import FileSigner, write_signing_key
from hesabketab.kernel.security.signing import SigningPurpose
from hesabketab.kernel.settings import SecretRef, Settings

__all__ = [
    "Business",
    "Draft",
    "Installation",
    "after_the_snapshot",
    "chain_is_whole",
    "everything",
    "installation",
    "resign",
    "seed_business",
]

EXPORTS = "/api/v1/core/exports"
TOTP_SECRET = b"\x07" * 20
API_KEY_HASH = b"\x21" * 32
PIN_HASH = "$argon2id$v=19$m=65536,t=3,p=1$" + "B" * 22 + "$" + "B" * 43


@dataclass(frozen=True)
class Installation:
    """یک نصب: پایگاه داده، ذخیره‌ساز و کلید اصلی خودش. `authority` زنجیرهٔ امضایی است که خودش با آن امضا می‌کند."""

    db: Database
    settings: Settings
    authority: Authority
    folder: Path

    @asynccontextmanager
    async def serving(self) -> AsyncIterator[None]:
        """فرایندی که روی پایگاه داده، ذخیره‌ساز و کلیدهای همین نصب کار می‌کند."""
        router = DbRouter(self.settings)
        previous = configure_db_router(router)
        try:
            with using_services(serving_with(self.settings)):
                yield
        finally:
            configure_db_router(previous)
            await router.dispose()

    def objects(self, tenant_id: UUID) -> list[Path]:
        return sorted(p for p in (self.folder / "objects" / "t" / str(tenant_id)).rglob("*") if p.is_file())

    async def export(
        self,
        tenant: SeedTenant,
        path: Path,
        *,
        purpose: ExportPurpose = "backup",
        recipient: X25519PrivateKey | None = None,
    ) -> ExportedPackage:
        public = None if recipient is None else PackageRecipient(recipient.public_key().public_bytes_raw())
        order = ExportOrder(uuid7(), tenant.ref, purpose, tenant.owner.user_id, recipient=public)
        async with self.serving():
            return await HkxExporter(export_signer(self.settings)).export(order, FileTarget(path))

    async def import_(
        self, path: Path, trusted: Authority, *, check: bool = False, unseal_with: X25519PrivateKey | None = None
    ) -> ImportResult:
        async with self.serving():
            with path.open("rb") as source, HkxPackage(source, trusted.keyring()) as package:
                importer = HkxImporter(self.db.dsn("hk_migrator"))
                return await importer.import_(package, check=check, unseal_with=unseal_with)


def installation(settings: Settings, db: Database, folder: Path) -> Installation:
    assert settings.db is not None
    folder.mkdir(exist_ok=True)
    logins = {}
    for role in ("app", "dispatcher"):
        (folder / f"{role}.dsn").write_text(db.dsn(f"hk_{role}"))
        logins[f"url_{'primary' if role == 'app' else role}"] = SecretRef.parse(f"file://{folder / f'{role}.dsn'}")
    settings = settings.model_copy(update={"db": settings.db.model_copy(update=logins)})
    authority = Authority()
    online = authority.online[SigningPurpose.EXPORT]
    key_file = folder / "export.key"
    write_signing_key(key_file, FileSigner(online.kid, SigningPurpose.EXPORT, online.pair._private))
    settings = file_settings(settings, folder)
    signing = settings.signing.model_copy(update={"export_key_file": key_file})
    return Installation(db, settings.model_copy(update={"signing": signing}), authority, folder)


def after_the_snapshot(monkeypatch: pytest.MonkeyPatch, action: Callable[[], Awaitable[None]]) -> None:
    """`action` یک بار میان پایان snapshot و خواندن محتوا و رازها اجرا می‌شود؛ همان لحظه‌ای که کسب‌وکار زنده هم می‌نویسد."""
    original, pending = export_package._Build._contents, [action]

    async def contents(self: Any, attached: Any) -> AsyncIterator[bytes]:
        while pending:
            await pending.pop()()
        async for chunk in original(self, attached):
            yield chunk

    monkeypatch.setattr(export_package._Build, "_contents", contents)


@dataclass
class Business:
    tenant: SeedTenant
    staff: Person
    gone: Person
    files: dict[UUID, bytes] = field(default_factory=dict)
    webhook_secret: str = ""


@dataclass
class Draft:
    """محتوای باز یک بسته که آزمون عوضش می‌کند. `raw` نام فایل ← بایت و `manifest` همان JSON است."""

    manifest: dict[str, Any]
    raw: dict[str, bytes]

    def lines(self, path: str) -> list[dict[str, Any]]:
        return [json.loads(line) for line in gzip.decompress(self.raw[path]).splitlines()]

    def replace_lines(self, path: str, found: list[dict[str, Any]], *, honest: bool = True) -> None:
        """`honest`: شمار و اندازه در manifest هم درست می‌شود؛ وگرنه manifest همان می‌ماند."""
        body = b"".join(json.dumps(line, ensure_ascii=False).encode() + b"\n" for line in found)
        self.raw[path] = gzip.compress(body, mtime=0)
        if honest:
            for info in (*self.manifest["tables"], *self.manifest["hooks"]):
                if info["file"] == path:
                    info.update(rows=len(found), bytes=len(body))


def resign(source: Path, target: Path, authority: Authority, change: Callable[[Draft], None], **signing: Any) -> Path:
    """سازنده‌ای که کلید امضا دارد ولی محتوایش نادرست است: بسته با همین کلید دوباره امضا می‌شود."""
    with zipfile.ZipFile(source) as archive:
        raw = {name: archive.read(name) for name in archive.namelist()}
    manifest = json.loads(raw.pop("manifest.json"))
    raw.pop("manifest.sig")
    draft = Draft(manifest, raw)
    change(draft)
    online = signing.get("online", authority.online[SigningPurpose.EXPORT])
    draft.manifest["signature"]["key_id"] = online.kid
    writer = HksbWriter()
    for name, body in draft.raw.items():
        writer.open(name)
        writer.write(body)
        writer.close(listed=not name.startswith("files/") or name == "files/index.jsonl")
    writer.finish(draft.manifest, online.pair.sign)
    target.write_bytes(writer.take())
    return target


async def seed_business(home: Installation, tenant: SeedTenant) -> Business:
    """در هر جدول core که با بسته می‌رود دست‌کم یک ردیف. سرویس محصول هر جا که خودش بی‌واسطه می‌نویسد، وگرنه SQL."""
    db, owner = home.db, tenant.owner
    staff = holder(db, tenant, approver_role(db, tenant), company=[tenant.company_id])
    made = Business(tenant, staff, gone := person(db, tenant, "پیشین"))
    device = add_device(db, tenant)
    series = await ensure(tenant, series_spec(tenant))
    till = await ensure(tenant, device_spec(tenant, device))
    field_ = field_def("size", "text", is_indexed=True)
    template = offer_sms(db)
    with owned_documents():
        policy = await make_policy(tenant, step(staff))
        asked = await submit(owner, subject(tenant))
    open_support_session(db, tenant, "read_only")
    async with home.serving():
        async with unit_of_work(ctx_for(owner), TxMode.WRITE) as uow:
            await ensure_core_schedules(uow)
            for name, body in (("قرارداد.pdf", PDF), ("logo.png", PNG)):
                stored = await AttachmentService().upload(uow, stream=once(body), file_name=name)
                made.files[stored.id] = body
            hook = WebhookEndpointIn(url="https://hooks.example.com/in", event_types=["core.attachment.scanned"])
            created = await WebhookService().create_endpoint(uow, hook)
            assert created.secret is not None
            made.webhook_secret = created.secret
            await NotificationService().notify(
                uow,
                category="core.system",
                template_code=template,
                params={"text": "نمونه"},
                recipients=[Recipient(user_id=staff.user_id)],
                resource=ResourceRef("core.approval_request", asked),
            )
            for _ in range(3):
                await NumberingService().allocate(
                    uow,
                    company_id=tenant.company_id,
                    doc_type=INVOICE,
                    series_id=series,
                    doc_id=uuid7(),
                    doc_date=datetime.now(UTC).date(),  # noqa: TID251 — روز سند
                )
        place = SealAad(None, "core.user_credential", staff.user_id, "totp_secret_enc")
        sealed = await service_runtime().keys().seal(None, KeyPurpose.GENERIC, TOTP_SECRET, place)
        _credentials(db, staff.user_id, sealed.dump(), sealed.key_id)
    await act(tenant, "core.test.one", "core.test.two")
    with db.admin() as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant.id),))
        conn.execute("SELECT core.audit_checkpoint_create()")
        add_field(conn, tenant.id, field_)
        party = add_party(conn, tenant, {"size": "بزرگ"})
        about = {
            "tenant": tenant.id, "owner": owner.user_id, "staff": staff.user_id, "company": tenant.company_id,
            "branch": tenant.branch_id, "device": device, "till": till, "membership": staff.membership_id,
            "pin": PIN_HASH, "hash": API_KEY_HASH, "party": party, "policy": policy.id, "asked": asked,
            "template": template, "file": next(iter(made.files)), "gone": gone.membership_id,
            "prefix": "hk_test_" + base64.b32encode(secrets.token_bytes(10)).decode().lower(),
                    }  # fmt: skip
        for statement in _ROWS:
            conn.execute(statement, about)
    return made


def _credentials(db: Database, user_id: UUID, totp: bytes, key_ref: str) -> None:
    with db.admin() as conn:
        conn.execute(
            "UPDATE core.user_credential SET totp_secret_enc = %s, totp_key_ref = %s, totp_enabled_at = now()"
            " WHERE user_id = %s",
            (totp, key_ref, user_id),
        )
        conn.execute(
            "INSERT INTO core.user_recovery_code (user_id, generation, code_hash) VALUES (%s, 1, sha256(%s))",
            (user_id, user_id.bytes),
        )


_ROWS = (
    "INSERT INTO core.member_pin (tenant_id, membership_id, pin_hash) VALUES (%(tenant)s, %(membership)s, %(pin)s)",
    "INSERT INTO core.api_key (tenant_id, user_id, name, prefix, secret_hash, expires_at, created_by)"
    " VALUES (%(tenant)s, %(owner)s, 'همگام‌سازی', %(prefix)s, %(hash)s, now() + interval '30 days', %(owner)s)",
    "INSERT INTO core.sod_rule (tenant_id, code, name, kind, permission_a, permission_b)"
    " VALUES (%(tenant)s, 'custom.pair', 'دو نفر', 'static_conflict', 'core.member.read', 'core.role.read')",
    "INSERT INTO core.audit_anchor (tenant_id, checkpoint_id, target, anchor_ref)"
    " SELECT tenant_id, id, 'printed_report', 'برگ ۱' FROM core.audit_checkpoint WHERE tenant_id = %(tenant)s",
    "INSERT INTO core.number_counter (tenant_id, series_id, period_key, next_value)"
    " VALUES (%(tenant)s, %(till)s, 'jy:1405', 1)",
    "UPDATE core.number_counter SET next_value = 101 WHERE tenant_id = %(tenant)s AND series_id = %(till)s",
    "INSERT INTO core.number_reservation (tenant_id, series_id, period_key, device_id, range_start, range_end)"
    " VALUES (%(tenant)s, %(till)s, 'jy:1405', %(device)s, 1, 100)",
    "INSERT INTO core.setting_value (tenant_id, setting_key, level, value, updated_by)"
    " VALUES (%(tenant)s, 'core.attachment.max_size_bytes', 'tenant', '5000000', %(owner)s)",
    "INSERT INTO core.attachment_link (tenant_id, attachment_id, owner_module, owner_type, owner_id, role, created_by)"
    " VALUES (%(tenant)s, %(file)s, 'parties', 'parties.party', %(party)s, 'attachment', %(owner)s)",
    "INSERT INTO core.approval_decision (tenant_id, request_id, step_no, decided_by, decision, comment)"
    " VALUES (%(tenant)s, %(asked)s, 1, %(staff)s, 'approve', 'درست است')",
    "INSERT INTO core.notification_template (tenant_id, code, channel, locale, body, updated_by)"
    " VALUES (%(tenant)s, %(template)s, 'in_app', 'fa-IR', 'خبر ما: {text}', %(owner)s)",
    "INSERT INTO core.notification_preference (tenant_id, user_id, category, channel, enabled)"
    " VALUES (%(tenant)s, %(staff)s, 'core.system', 'email', false)",
    "INSERT INTO core.retention_override (tenant_id, class_code, period, set_by)"
    " VALUES (%(tenant)s, 'notification', interval '90 days', %(owner)s)",
    "INSERT INTO core.legal_hold (tenant_id, scope, subject_type, subject_id, reason, placed_by)"
    " VALUES (%(tenant)s, 'subject', 'party', %(party)s, 'پروندهٔ دادگاه', %(owner)s)",
    "INSERT INTO core.data_subject_request (tenant_id, subject_type, subject_id, request_type, requested_via,"
    " requested_by) VALUES (%(tenant)s, 'user', %(staff)s, 'access', 'tenant_admin', %(owner)s)",
    "INSERT INTO core.print_template (tenant_id, model_code, code, name, paper, source, created_by)"
    " SELECT %(tenant)s, code, 'mine', 'قالب من', 'a4', 'tenant', %(owner)s FROM core.print_model ORDER BY 1 LIMIT 1",
    "INSERT INTO core.print_template_version (tenant_id, template_id, version_no, body, body_sha256)"
    " SELECT tenant_id, id, 1, '<p>سلام</p>', sha256(convert_to('<p>سلام</p>', 'UTF8')) FROM core.print_template"
    "  WHERE tenant_id = %(tenant)s",
    "INSERT INTO core.sms_usage (tenant_id, purged_parts) VALUES (%(tenant)s, 7)",
    "INSERT INTO core.letterhead (tenant_id, company_id, address, postal_code)"
    " VALUES (%(tenant)s, %(company)s, 'تهران، خیابان نمونه', '1234567890')",
    "UPDATE core.tenant_membership SET status = 'removed' WHERE tenant_id = %(tenant)s AND id = %(gone)s",
)


def everything(db: Database, tenant_id: UUID, *, skip: Collection[str] = ()) -> dict[str, list[dict[str, Any]]]:
    """همهٔ ردیف‌های مستأجر در جدول‌هایی که با بسته می‌روند، بی ستون راز؛ مرتب و قابل مقایسه میان دو پایگاه داده."""
    found: dict[str, list[dict[str, Any]]] = {}
    with db.admin() as conn:
        registry = conn.execute(
            "SELECT schema_name, table_name, secret_columns FROM core.export_table_registry WHERE mode <> 'skip'"
        ).fetchall()
        for schema, table, hidden in registry:
            name = f"{schema}.{table}"
            if name in skip:
                continue
            lines = conn.execute(
                f"SELECT (to_jsonb(t) - %s::text[])::text FROM {schema}.{table} t WHERE tenant_id = %s ORDER BY 1",
                (hidden, tenant_id),
            ).fetchall()
            if lines:
                found[name] = [json.loads(str(line)) for (line,) in lines]
    return found


def chain_is_whole(db: Database, tenant_id: UUID) -> int:
    """زنجیرهٔ ممیزی با هر دو راستی‌آزما درست است؛ شمار ردیف‌ها برمی‌گردد."""
    with db.admin() as conn:
        assert sql_problems(conn, tenant_id) == []
        chain = read_chain(conn, tenant_id)
    assert chain.problems() == []
    return len(chain.rows)
