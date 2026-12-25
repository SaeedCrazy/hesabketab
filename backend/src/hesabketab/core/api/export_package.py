"""ساخت بستهٔ `.hkx` یک مستأجر از یک snapshot (۰۲ §۵.۱۵؛ ADR 0018).

همهٔ ردیف‌ها، خروجی قلاب‌ها و جمع‌های کنترلی از یک تراکنش `SERIALIZABLE READ ONLY DEFERRABLE` با نقش `hk_app` و RLS می‌آیند؛
پس ردیف مستأجر دیگر حتی با خطای یک پرس‌وجو هم به بسته نمی‌رسد. پس از پایان آن تراکنش محتوای پیوست‌ها از ذخیره‌ساز نوشته
می‌شود، تا دقیقه‌ها خواندن پرونده افق پاک‌سازی پایگاه داده را نگه ندارد.

بسته از آغاز تا پایان جریان است: صادرکننده تکه می‌دهد و مقصد همان لحظه می‌نویسد. در حافظه فقط manifest و فهرست نام
پرونده‌ها می‌ماند. manifest و امضایش آخر نوشته می‌شوند، پس بستهٔ ناتمام هرگز امضا ندارد.
"""

from __future__ import annotations

import asyncio
import json
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import timedelta
from typing import IO, Any
from uuid import UUID

import structlog

from hesabketab.contracts.control import ExportPurpose
from hesabketab.core.api.export_hooks import ExportContext, ExportHook, HookFile, HookOutput
from hesabketab.core.domain.attachments import FileDamagedError
from hesabketab.core.domain.audit import AUDIT_FORMAT
from hesabketab.core.domain.hkx import (
    FILE_INDEX,
    MAX_FILES,
    SECRETS,
    ExportManifest,
    HkxError,
    LineEncoder,
    PackageRecipient,
    SealedSecrets,
    SecretBox,
    attached_file,
    hook_file,
    table_file,
)
from hesabketab.core.infra.export import CatalogTable, ExportReader
from hesabketab.core.infra.export_files import ExportTarget, Metered
from hesabketab.kernel.canonical import json_ready
from hesabketab.kernel.context import Isolation, RequestContext, TenantRef, TxMode
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.installed import InstalledModules, installed_modules
from hesabketab.kernel.jobs.spec import ProgressReport
from hesabketab.kernel.security.hksb import HksbKind, HksbLimits, HksbWriter
from hesabketab.kernel.security.signers import Signer
from hesabketab.kernel.storage import ObjectMissingError
from hesabketab.kernel.text.normalize import NORMALIZER_VERSION
from hesabketab.kernel.time.clock import Clock, SystemClock

__all__ = ["ExportOrder", "ExportedPackage", "HkxExporter", "PackageRecipient"]

log = structlog.get_logger(__name__)

# مرتب‌سازی یک جدول بزرگ بیش از سقف عادی یک دستور طول می‌کشد
_STATEMENT = timedelta(minutes=30)
_FLUSH = 256 << 10
_SPOOL = 4 << 20


@dataclass(frozen=True, slots=True)
class ExportOrder:
    export_id: UUID
    tenant: TenantRef
    purpose: ExportPurpose
    requested_by_user_id: UUID | None = None
    requested_by_staff_id: UUID | None = None
    recipient: PackageRecipient | None = None  # None: بسته هیچ رازی ندارد


@dataclass(frozen=True, slots=True)
class ExportedPackage:
    manifest: Mapping[str, Any] = field(repr=False)  # کامل، با فهرست پرونده‌ها
    signature: bytes
    kid: str
    sha256: bytes  # از خود `.hkx`، پیش از رمز ذخیره‌ساز
    size: int


class HkxExporter:
    def __init__(self, signer: Signer, *, clock: Clock | None = None, modules: InstalledModules | None = None) -> None:
        self._signer = signer
        self._clock = clock or SystemClock()
        self._modules = modules

    async def export(
        self, order: ExportOrder, target: ExportTarget, *, report: ProgressReport | None = None
    ) -> ExportedPackage:
        """صدور کامل. اجازه، تخلیهٔ نویسنده‌ها و مانع صدور کار فراخوان است (`ExportService`، `core.export.build`)."""
        build = _Build(order, self._signer, self._clock, self._modules or installed_modules(), report)
        try:
            # بسته شدن جریان در همین task: تراکنش snapshot حتی اگر مقصد نیمه‌کاره رها کند همان لحظه پایان می‌گیرد
            async with aclosing(build.stream()) as content:
                metered = Metered(content)
                await target.write(metered)
        except HkxError as exc:
            log.error("export_failed", export_id=str(order.export_id), reason=str(exc))
            raise ProblemError(ErrorCode.EXPORT_TOO_LARGE) from None
        manifest, signature = build.signed
        return ExportedPackage(manifest, signature, self._signer.kid, metered.sha256, metered.size)


@dataclass(slots=True)
class _HookResult:
    module: str
    hook: ExportHook
    output: HookOutput
    encoder: LineEncoder | None = None
    files: int = 0
    file_bytes: int = 0

    def info(self) -> dict[str, Any]:
        encoder = self.encoder
        return {
            "name": self.hook.name,
            "module": self.module,
            "tables": list(self.hook.tables),
            "file": hook_file(self.hook.name) if encoder is not None and encoder.rows else None,
            "rows": encoder.rows if encoder else 0,
            "bytes": encoder.bytes if encoder and encoder.rows else 0,
            "files": self.files,
            "file_bytes": self.file_bytes,
        }


class _Build:
    signed: tuple[Mapping[str, Any], bytes]

    def __init__(
        self,
        order: ExportOrder,
        signer: Signer,
        clock: Clock,
        modules: InstalledModules,
        report: ProgressReport | None,
    ) -> None:
        self._order = order
        self._signer = signer
        self._clock = clock
        self._report = report
        self._writer = HksbWriter()
        self._out = bytearray()
        self._hooks = [
            _HookResult(spec.name, modules.resolve(ref)(), HookOutput())
            for spec in modules
            for ref in spec.export_hooks
        ]
        self._totals = [modules.resolve(ref)() for spec in modules for ref in spec.control_totals]
        self._manifest: dict[str, Any] = {}

    # ------------------------------------------------------------ جریان

    async def stream(self) -> AsyncGenerator[bytes]:
        try:
            with tempfile.SpooledTemporaryFile(max_size=_SPOOL) as attached:
                context = RequestContext.system(self._order.tenant, request_id=f"export-{self._order.export_id}")
                async with unit_of_work(
                    context, TxMode.READ, isolation=Isolation.SNAPSHOT, statement_timeout=_STATEMENT
                ) as uow:
                    conn = await uow.session.connection()
                    async with aclosing(self._rows(ExportReader(conn, self._order.tenant.tenant_id), conn)) as rows:
                        async for chunk in rows:
                            yield chunk
                    async with aclosing(self._index(attached)) as index:
                        async for chunk in index:
                            yield chunk
                async with aclosing(self._contents(attached)) as contents:
                    async for chunk in contents:
                        yield chunk
            if self._order.recipient is not None:
                async with aclosing(self._secrets(self._order.recipient)) as sealed:
                    async for chunk in sealed:
                        yield chunk
            self._finish()
            yield self._take(everything=True)
        finally:
            self._writer.discard()

    def _take(self, *, everything: bool = False) -> bytes:
        """تکهٔ کوچک نگه داشته می‌شود تا مقصد برای هر چند بایت یک بار دیسک نرود."""
        self._out += self._writer.take()
        if not everything and len(self._out) < _FLUSH:
            return b""
        taken = bytes(self._out)
        self._out.clear()
        return taken

    # ------------------------------------------------------------ درون snapshot

    async def _rows(self, reader: ExportReader, conn: Any) -> AsyncGenerator[bytes]:
        facts, tenant, catalog = await reader.facts(), await reader.tenant(), await reader.catalog()
        order = self._order
        now = self._clock.now()
        self._manifest = {
            "format": "hkx/1",
            "generator": {
                "app": "hesabketab",
                "app_version": facts.app_version,
                "schema_version": f"alembic:{facts.schema_head}",
                "normalizer": NORMALIZER_VERSION,
                "audit_format": AUDIT_FORMAT,
            },
            "export_id": order.export_id,
            "purpose": order.purpose,
            "exported_at": now,
            "signed_at": now,
            "source": {
                "deployment": tenant.deployment,
                "realm_id": facts.install_id,
                "placement": facts.placement,
            },
            "tenant": {
                "id": tenant.id,
                "slug": tenant.slug,
                "display_name": tenant.display_name,
                "locale": tenant.locale,
                "timezone": tenant.timezone,
            },
            "snapshot": {
                "isolation": "serializable_read_only_deferrable",
                "pg_version": facts.pg_version,
                "txid_snapshot": facts.txid_snapshot,
            },
            "compression": "gzip",
            "signature": {"alg": "Ed25519", "key_id": self._signer.kid, "file": "manifest.sig"},
        }
        plain = [table for table in catalog if table.mode == "rows"]
        await self._require_hooks(reader, [table for table in catalog if table.mode == "hook"])
        steps, done = len(plain) + len(self._hooks) + 1, 0
        tables: list[dict[str, Any]] = []
        for table in plain:
            async for chunk in self._table(reader, table, tables):
                yield chunk
            done += 1
            await self._tell(done, steps)
        context = ExportContext(
            export_id=order.export_id,
            tenant_id=order.tenant.tenant_id,
            purpose=order.purpose,
            requested_by_user_id=order.requested_by_user_id,
            requested_by_staff_id=order.requested_by_staff_id,
            recipient_fingerprint=order.recipient.fingerprint if order.recipient else None,
            snapshot=facts.txid_snapshot,
        )
        for result in self._hooks:
            result.output = await result.hook.export(conn, context)
            if result.output.lines is not None:
                result.encoder = LineEncoder()
                async for chunk in self._lines(hook_file(result.hook.name), result.output.lines, result.encoder):
                    yield chunk
            done += 1
            await self._tell(done, steps)
        self._manifest["tables"] = tables
        self._manifest["control_totals"] = {
            total.key: json_ready(await total.compute(conn, order.tenant.tenant_id)) for total in self._totals
        }

    async def _require_hooks(self, reader: ExportReader, hooked: list[CatalogTable]) -> None:
        """جدولی که شکل ویژه دارد و قلابش هنوز نیامده فقط وقتی مانع است که این مستأجر در آن ردیف داشته باشد.

        گفت‌وگوهای دستیار را RLS از خود صادرکننده هم پنهان می‌کند (RV-AST-01) و عمداً در بسته نیستند.
        """
        known = {table for result in self._hooks for table in result.hook.tables}
        for table in hooked:
            if table.name not in known and await reader.has_rows(table):
                raise ProblemError(ErrorCode.INTERNAL_EXPORT_HOOK_MISSING, params={"table": table.name})

    async def _table(
        self, reader: ExportReader, table: CatalogTable, tables: list[dict[str, Any]]
    ) -> AsyncIterator[bytes]:
        withheld, encoder = await reader.held_secrets(table), LineEncoder()
        async for chunk in self._lines(table_file(table.name), reader.rows(table), encoder):
            yield chunk
        tables.append(
            {
                "schema": table.schema,
                "table": table.table,
                "module": table.module,
                "order": table.order,
                "file": table_file(table.name) if encoder.rows else None,
                "rows": encoder.rows,
                "bytes": encoder.bytes,
                "columns": [{"name": c.name, "type": c.type} for c in table.stored],
                "withheld": withheld,
            }
        )

    async def _lines(self, path: str, lines: AsyncIterator[str], encoder: LineEncoder) -> AsyncGenerator[bytes]:
        """پرونده با نخستین خط باز می‌شود؛ جدول خالی پرونده ندارد."""
        async for line in lines:
            if not encoder.rows:
                self._writer.open(path)
            self._writer.write(encoder.feed(line))
            if chunk := self._take():
                yield chunk
        if encoder.rows:
            self._writer.write(encoder.finish())
            self._writer.close()

    async def _index(self, attached: IO[bytes]) -> AsyncGenerator[bytes]:
        """فهرست امضاشدنی پیوست‌ها. نشانی و کلید مهرشدهٔ هرکدام فقط در پروندهٔ موقت می‌ماند، نه در بسته."""
        count = 0
        for number, result in enumerate(self._hooks):
            if result.output.files is None:
                continue
            async for file in result.output.files:
                if not count:
                    self._writer.open(FILE_INDEX)
                count += 1
                if count > MAX_FILES:
                    raise HkxError(f"more than {MAX_FILES} files")
                result.files += 1
                result.file_bytes += file.size
                path = attached_file(result.hook.name, file.name)
                entry = {"path": path, "bytes": file.size, "sha256": file.sha256}
                self._writer.write(json.dumps(entry, separators=(",", ":")).encode() + b"\n")
                kept = [number, file.name, file.size, file.sha256, dict(file.handle)]
                attached.write(json.dumps(kept).encode() + b"\n")
                if chunk := self._take():
                    yield chunk
        if count:
            self._writer.close()
            self._manifest["file_index"] = FILE_INDEX

    # ------------------------------------------------------------ پس از snapshot

    async def _contents(self, attached: IO[bytes]) -> AsyncGenerator[bytes]:
        attached.seek(0)
        for line in attached:
            number, name, size, sha256, handle = json.loads(line)
            result, file = self._hooks[number], HookFile(name, size, sha256, handle)
            path = attached_file(result.hook.name, name)
            self._writer.open(path)
            assert result.output.read is not None  # noqa: S101 — قلابی که پرونده می‌دهد خواندنش را هم می‌دهد
            try:
                async for part in result.output.read(file):
                    self._writer.write(part)
                    if chunk := self._take():
                        yield chunk
            except (ObjectMissingError, FileDamagedError) as exc:
                raise self._damaged(path, str(exc)) from None
            written = self._writer.close(listed=False)
            if (written.size, written.sha256) != (file.size, file.sha256):
                raise self._damaged(path, "its content differs from the recorded hash")

    def _damaged(self, path: str, reason: str) -> ProblemError:
        """بستهٔ بی یک پیوست ساخته نمی‌شود؛ مشتری گمان می‌کرد همه‌چیز را دارد."""
        log.error("export_file_unreadable", export_id=str(self._order.export_id), path=path, reason=reason)
        return ProblemError(ErrorCode.INTERNAL_EXPORT_FILE_UNREADABLE)

    async def _secrets(self, recipient: PackageRecipient) -> AsyncGenerator[bytes]:
        box = SecretBox.seal_for(recipient, self._order.export_id)
        encoder = _PlainLines()
        self._writer.open(SECRETS)
        async for sealed in box.seal(encoder.feed(self._hooks)):
            self._writer.write(sealed)
            if chunk := self._take():
                yield chunk
        self._writer.close()
        info = SealedSecrets(
            recipient_fingerprint=recipient.fingerprint,
            ephemeral_public=box.ephemeral.hex(),
            rows=encoder.rows,
            bytes=encoder.bytes,
        )
        self._manifest["secrets"] = info.model_dump(mode="json")

    def _finish(self) -> None:
        self._manifest["hooks"] = [result.info() for result in self._hooks]
        manifest = json_ready(self._manifest)
        raw, signature = self._writer.finish(manifest, self._signer.sign)
        if len(raw) > (cap := HksbLimits().manifest_cap(HksbKind.EXPORT)):
            raise HkxError(f"the manifest takes {len(raw)} bytes; a reader accepts {cap}")
        ExportManifest.model_validate_json(raw)  # هیچ بسته‌ای که خود درون‌ریز نپذیرد بیرون نمی‌رود
        self.signed = json.loads(raw), signature

    async def _tell(self, done: int, total: int) -> None:
        """خبر پیشرفت تراکنش کوتاه خودش را می‌خواهد و این task هنوز در تراکنش snapshot است؛ پس در task جدا می‌رود."""
        if self._report is not None:
            await asyncio.create_task(_reported(self._report, done, total))


async def _reported(report: ProgressReport, done: int, total: int) -> None:
    await report(done, total)


class _PlainLines:
    def __init__(self) -> None:
        self.rows = 0
        self.bytes = 0

    async def feed(self, hooks: list[_HookResult]) -> AsyncGenerator[bytes]:
        for result in hooks:
            if result.output.secrets is None:
                continue
            async for secret in result.output.secrets():
                line = json.dumps({"hook": result.hook.name, "secret": json_ready(secret)}).encode() + b"\n"
                self.rows += 1
                self.bytes += len(line)
                yield line
