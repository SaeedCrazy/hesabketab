"""بخش‌های دیگر core در بستهٔ `.hkx`: پیوست‌ها، رازها و جمع‌های کنترلی (۰۲ §۵.۱۵؛ ADR 0018). هویت در `export_identity` است.

راز (hash رمز و PIN، راز TOTP، کد بازیابی، کلید API، راز webhook) هرگز در `data/` یا `hooks/` نیست؛ فقط در `secrets.enc`
و فقط وقتی بسته برای یک کلید گیرنده ساخته می‌شود. بی آن، در مقصد هر کس با کد پیامکی وارد می‌شود و رمز تازه می‌سازد، PIN و
کلید API دوباره داده می‌شود و webhook خاموش می‌ماند تا راز تازه بگیرد.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Collection, Mapping, Sequence
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncConnection

from hesabketab.core.api.export_hooks import ExportContext, HookFile, HookInput, HookOutput, ImportContext, ImportReport
from hesabketab.core.domain.attachments import FileDamagedError
from hesabketab.core.domain.hkx import HkxError
from hesabketab.core.domain.webhooks import new_secret
from hesabketab.core.infra.attachments_content import DESTROYED
from hesabketab.core.infra.export import stream_lines
from hesabketab.core.infra.export_import import ImportWriter
from hesabketab.core.infra.notifications_runtime import service_runtime
from hesabketab.kernel.context import RequestContext, TenantRef, TenantStatus, TxMode
from hesabketab.kernel.db.engine import LOCAL_CELL
from hesabketab.kernel.db.uow import unit_of_work
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.security.keys import KeyPurpose, SealAad, SealedBlob
from hesabketab.kernel.storage import ObjectMissingError

__all__ = ["AttachmentContents", "AuditHeads", "CoreImportChecks", "NumberHeads", "TenantSecrets"]

_BUCKET = "files"  # همان نام `AttachmentService`
_BATCH = 200
_WEBHOOK = "core.webhook_endpoint"
_REMOVED = "removed"


class AttachmentContents:
    """`core.attachment`: ردیف‌ها، و محتوای باز فایل‌هایی که هنوز محتوا دارند. محتوا در مقصد با کلید همان‌جا دوباره رمز
    می‌شود.

    فایل آلوده محتوا نمی‌برد. فایل بررسی‌نشده در مقصد دوباره اسکن می‌شود.
    """

    name: Final = "core.attachment"
    tables: Final = ("core.attachment",)

    _WITH_CONTENT = ("uploaded", "scanning", "clean", "scan_failed")
    _ROWS = """SELECT (to_jsonb(a) - 'encryption_key_ref')::text FROM core.attachment a
                WHERE a.tenant_id = :tenant ORDER BY a.id"""
    _FILES = """
      SELECT jsonb_build_object('id', a.id, 'size', a.size_bytes, 'sha256', encode(a.sha256, 'hex'),
                                'object_key', a.object_key, 'key_ref', a.encryption_key_ref)::text
        FROM core.attachment a WHERE a.tenant_id = :tenant AND a.status = ANY(CAST(:kept AS text[])) ORDER BY a.id"""

    async def export(self, conn: AsyncConnection, ctx: ExportContext) -> HookOutput:
        return HookOutput(
            lines=stream_lines(conn, self._ROWS, {"tenant": ctx.tenant_id}),
            files=self._files(conn, ctx),
            read=lambda file: self._content(ctx, file),
        )

    async def _content(self, ctx: ExportContext, file: HookFile) -> AsyncIterator[bytes]:
        name, key_ref = UUID(file.name), file.handle["key_ref"]
        opened = service_runtime().vault.open(
            file.handle["object_key"], key_ref, tenant_id=ctx.tenant_id, attachment_id=name
        )
        try:
            async for part in opened:
                yield part
        except (ObjectMissingError, FileDamagedError):
            # حذف و نگهداری پس از COMMIT ردیف سراغ شیء می‌روند؛ پس اگر ردیف هنوز همان است، خود شیء گم یا خراب شده است
            async with unit_of_work(_reader(ctx), TxMode.READ) as uow:
                kept = await uow.session.scalar(
                    _STILL_KEPT, {"tenant": ctx.tenant_id, "id": name, "key_ref": key_ref, "kept": self._kept()}
                )
            if kept:
                raise
            raise ProblemError(ErrorCode.EXPORT_SOURCE_CHANGED) from None

    @classmethod
    def _kept(cls) -> list[str]:
        return list(cls._WITH_CONTENT)

    async def _files(self, conn: AsyncConnection, ctx: ExportContext) -> AsyncIterator[HookFile]:
        params = {"tenant": ctx.tenant_id, "kept": self._kept()}
        async for line in stream_lines(conn, self._FILES, params):
            row = json.loads(line)
            handle = {"object_key": row["object_key"], "key_ref": row["key_ref"]}
            yield HookFile(row["id"], row["size"], row["sha256"], handle)

    async def import_(self, conn: AsyncConnection, ctx: ImportContext, data: HookInput) -> ImportReport:
        writer = ImportWriter(conn, ctx.tenant_id)
        table = (await writer.catalog())["core.attachment"]
        backend = service_runtime().settings.object_store.kind
        rows = files = 0
        batch: list[str] = []
        for line in data.lines():
            row = json.loads(line)
            row |= {"storage_backend": backend, "bucket": _BUCKET, "encryption_key_ref": DESTROYED}
            if row["status"] in self._WITH_CONTENT:
                row["encryption_key_ref"] = await self._store(ctx, data, row)
                files += 1
                if row["status"] == "scanning":
                    row["status"] = "uploaded"
            batch.append(json.dumps(row, ensure_ascii=False))
            if len(batch) == _BATCH:
                rows += await writer.insert(table, batch)
                batch = []
        rows += await writer.insert(table, batch)
        if files != len(data.files):
            raise HkxError("core.attachment: the package has files that belong to no row")
        return ImportReport({table.name: rows}, files=files)

    async def _store(self, ctx: ImportContext, data: HookInput, row: Mapping[str, Any]) -> str:
        """محتوا پیش از ردیفش نوشته می‌شود. اگر درون‌ریزی برگردد شیء نیمه‌راه پاک می‌شود؛ کلیدش هم جایی ثبت نشده است."""
        name, file = row["id"], data.files.get(row["id"])
        if file is None or (file.size, f"\\x{file.sha256}") != (row["size_bytes"], row["sha256"]):
            raise HkxError(f"core.attachment: the content of {name} is missing or is not the recorded one")
        if row["object_key"].split("/")[:2] != ["t", str(ctx.tenant_id)]:
            raise HkxError(f"core.attachment: {name} has an object key outside this tenant")
        vault, attachment_id, object_key = service_runtime().vault, UUID(name), str(row["object_key"])
        key, key_ref = await vault.new_key(ctx.tenant_id, attachment_id)
        if not ctx.check:

            async def forget() -> None:
                await vault.delete(object_key)

            data.undo(forget)
            await vault.delete(object_key)  # بازماندهٔ درون‌ریزی کشته‌شدهٔ همین بسته
            content = data.read(name)
            await vault.put(object_key, content, key=key, tenant_id=ctx.tenant_id, attachment_id=attachment_id)
        return key_ref


_STILL_KEPT = text("""
  SELECT true FROM core.attachment
   WHERE tenant_id = :tenant AND id = :id AND encryption_key_ref = :key_ref AND status = ANY(CAST(:kept AS text[]))""")


def _reader(ctx: ExportContext) -> RequestContext:
    ref = TenantRef(ctx.tenant_id, "", LOCAL_CELL, TenantStatus.ACTIVE)
    return RequestContext.system(ref, request_id=f"export-{ctx.export_id}")


class TenantSecrets:
    """`core.secrets`: hash کلیدهای API و PINها و راز webhookها. جدولی ندارد؛ ردیف‌ها پیش از آن در `data/` آمده‌اند."""

    name: Final = "core.secrets"
    tables: Final[tuple[str, ...]] = ()

    async def export(self, conn: AsyncConnection, ctx: ExportContext) -> HookOutput:
        if ctx.recipient_fingerprint is None:
            return HookOutput()
        hashes = (await conn.execute(_HASHES, {"tenant": ctx.tenant_id})).all()
        endpoints = (await conn.execute(_ENDPOINTS, {"tenant": ctx.tenant_id, "removed": _REMOVED})).all()
        return HookOutput(secrets=lambda: _opened(ctx.tenant_id, hashes, endpoints))

    async def import_(self, conn: AsyncConnection, ctx: ImportContext, data: HookInput) -> ImportReport:
        restored: dict[str, list[UUID]] = {"core.api_key": [], "core.member_pin": [], _WEBHOOK: []}
        for secret in data.secrets or ():
            row_id = UUID(secret["id"])
            if secret["table"] not in restored:
                raise HkxError("core.secrets: the package has a secret of an unknown table")
            await _put_secret(conn, ctx, secret, row_id)
            restored[secret["table"]].append(row_id)
        await _close_without_secret(conn, ctx, restored["core.api_key"], restored[_WEBHOOK])
        return ImportReport()


_HASHES = text("""
  SELECT 'core.api_key' AS "table", id, encode(secret_hash, 'hex') AS hash FROM core.api_key
   WHERE tenant_id = :tenant AND revoked_at IS NULL
  UNION ALL SELECT 'core.member_pin', id, pin_hash FROM core.member_pin WHERE tenant_id = :tenant
   ORDER BY 1, 2""")
_ENDPOINTS = text("""
  SELECT id, secret_sealed, secret_prev_sealed FROM core.webhook_endpoint
   WHERE tenant_id = :tenant AND disabled_reason IS DISTINCT FROM :removed ORDER BY id""")
_PUT_KEY = text("UPDATE core.api_key SET secret_hash = decode(:hash, 'hex') WHERE tenant_id = :tenant AND id = :id")
_PUT_PIN = text("UPDATE core.member_pin SET pin_hash = :hash WHERE tenant_id = :tenant AND id = :id")
_PUT_WEBHOOK = text("""
  UPDATE core.webhook_endpoint SET
         secret_sealed = :secret, secret_prev_sealed = :previous,
         secret_prev_expires_at = CASE WHEN CAST(:previous AS bytea) IS NULL THEN NULL ELSE secret_prev_expires_at END
   WHERE tenant_id = :tenant AND id = :id""")
# کلیدی که hash آن نیامده هیچ‌وقت باز نمی‌شود؛ در فهرست هم باید باطل دیده شود، نه فعال
_REVOKE_KEYS = text("""
  UPDATE core.api_key SET revoked_at = now(), revoked_by = created_by
   WHERE tenant_id = :tenant AND revoked_at IS NULL AND id <> ALL(CAST(:restored AS uuid[]))""")
_LOST_WEBHOOKS = text("""
  UPDATE core.webhook_endpoint SET
         secret_sealed = CASE WHEN disabled_reason = :removed THEN ''::bytea ELSE secret_sealed END,
         status = 'disabled', disabled_reason = coalesce(disabled_reason, 'secret_missing'),
         secret_prev_sealed = NULL, secret_prev_expires_at = NULL
   WHERE tenant_id = :tenant AND id <> ALL(CAST(:restored AS uuid[])) RETURNING id, disabled_reason""")


async def _opened(
    tenant_id: UUID, hashes: Sequence[Row[Any]], endpoints: Sequence[Row[Any]]
) -> AsyncIterator[Mapping[str, Any]]:
    """رازهای همان snapshot؛ فقط باز کردنشان پس از بسته شدن آن است."""
    for row in hashes:
        yield {"table": row.table, "id": row.id, "hash": row.hash}
    for row in endpoints:
        previous = row.secret_prev_sealed
        yield {
            "table": _WEBHOOK,
            "id": row.id,
            "secret": (await _unseal(tenant_id, row.id, "secret_sealed", row.secret_sealed)).hex(),
            "previous": None
            if previous is None
            else (await _unseal(tenant_id, row.id, "secret_prev_sealed", previous)).hex(),
        }


async def _put_secret(conn: AsyncConnection, ctx: ImportContext, secret: Mapping[str, Any], row_id: UUID) -> None:
    place = {"tenant": ctx.tenant_id, "id": row_id}
    if secret["table"] == _WEBHOOK:
        previous = secret["previous"]
        values = place | {
            "secret": await _seal(ctx.tenant_id, row_id, "secret_sealed", bytes.fromhex(secret["secret"])),
            "previous": None
            if previous is None
            else await _seal(ctx.tenant_id, row_id, "secret_prev_sealed", bytes.fromhex(previous)),
        }
        result = await conn.execute(_PUT_WEBHOOK, values)
    else:
        statement = _PUT_KEY if secret["table"] == "core.api_key" else _PUT_PIN
        result = await conn.execute(statement, place | {"hash": secret["hash"]})
    if result.rowcount != 1:
        raise HkxError(f"core.secrets: a secret of {secret['table']} belongs to no row")


async def _close_without_secret(
    conn: AsyncConnection, ctx: ImportContext, keys: Collection[UUID], endpoints: Collection[UUID]
) -> None:
    await conn.execute(_REVOKE_KEYS, {"tenant": ctx.tenant_id, "restored": list(keys)})
    lost = await conn.execute(
        _LOST_WEBHOOKS, {"tenant": ctx.tenant_id, "restored": list(endpoints), "removed": _REMOVED}
    )
    for row in lost.all():
        if row.disabled_reason != _REMOVED:
            # رازی که هیچ‌کس نمی‌داند: چرخش راز از همین‌جا کار می‌کند و تا آن وقت هیچ گیرنده‌ای امضا را نمی‌پذیرد
            sealed = await _seal(ctx.tenant_id, row.id, "secret_sealed", new_secret())
            place = {"tenant": ctx.tenant_id, "id": row.id}
            await conn.execute(_PUT_WEBHOOK, place | {"secret": sealed, "previous": None})


async def _seal(tenant_id: UUID, endpoint_id: UUID, column: str, secret: bytes) -> bytes:
    place = SealAad(tenant_id, _WEBHOOK, endpoint_id, column)
    return (await service_runtime().keys().seal(tenant_id, KeyPurpose.WEBHOOK_SECRET, secret, place)).dump()


async def _unseal(tenant_id: UUID, endpoint_id: UUID, column: str, sealed: bytes) -> bytes:
    place = SealAad(tenant_id, _WEBHOOK, endpoint_id, column)
    return await service_runtime().keys().unseal(tenant_id, KeyPurpose.WEBHOOK_SECRET, SealedBlob.load(sealed), place)


# ---------------------------------------------------------------- جمع‌های کنترلی و بررسی پایانی


async def _totals(conn: AsyncConnection, sql: str, tenant_id: UUID) -> list[dict[str, Any]]:
    rows: Sequence[Any] = (await conn.execute(text(sql), {"tenant": tenant_id})).mappings().all()
    return [dict(row) for row in rows]


class AuditHeads:
    """سر زنجیرهٔ ممیزی: هیچ ردیفی در راه کم و زیاد نشده است."""

    key: Final = "core.audit_heads"

    async def compute(self, conn: AsyncConnection, tenant_id: UUID) -> list[dict[str, Any]]:
        sql = """SELECT chain_no, last_seq::text AS last_seq, encode(last_hash, 'hex') AS last_hash
                   FROM core.audit_chain_head WHERE tenant_id = :tenant ORDER BY chain_no"""
        return await _totals(conn, sql, tenant_id)


class NumberHeads:
    """شمارندهٔ شماره‌ها: در مقصد نه شماره‌ای تکرار می‌شود و نه جا می‌افتد."""

    key: Final = "core.number_heads"

    async def compute(self, conn: AsyncConnection, tenant_id: UUID) -> list[dict[str, Any]]:
        sql = """SELECT series_id::text AS series_id, period_key, next_value::text AS next_value
                   FROM core.number_counter WHERE tenant_id = :tenant ORDER BY series_id, period_key"""
        return await _totals(conn, sql, tenant_id)


class CoreImportChecks:
    """نمایهٔ فیلدهای سفارشی مشتق است و با بسته نمی‌آید."""

    async def verify(self, conn: AsyncConnection, ctx: ImportContext) -> None:
        await ImportWriter(conn, ctx.tenant_id).reindex_custom_fields()
