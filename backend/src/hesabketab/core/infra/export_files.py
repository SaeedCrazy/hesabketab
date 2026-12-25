"""جای بستهٔ `.hkx` و کلیدی که آن را امضا می‌کند (۰۲ §۵.۱۵؛ ADR 0018).

بسته در همان لحظهٔ ساخت نوشته می‌شود و هرگز یک‌جا در حافظه نیست. در ذخیره‌ساز با کلید خودش رمز است؛ در پروندهٔ خط فرمان باز
است و فقط مالک آن را می‌خواند. پروندهٔ ناتمام نه به نام نهایی دیده می‌شود و نه می‌ماند.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
from collections.abc import AsyncIterable, AsyncIterator
from pathlib import Path
from typing import IO, Final, Protocol
from uuid import UUID

import structlog

from hesabketab.core.infra.attachments_content import ContentVault
from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.kernel.security.signers import FileSigner, SigningKeyError
from hesabketab.kernel.security.signing import SigningPurpose
from hesabketab.kernel.settings import Settings
from hesabketab.kernel.storage import tenant_key

__all__ = ["ExportTarget", "FileTarget", "Metered", "VaultTarget", "export_key", "export_signer"]

log = structlog.get_logger(__name__)


def export_signer(settings: Settings) -> FileSigner:
    """کلید `export` همین نصب؛ تنها کلید خصوصی امضا در صفحهٔ داده."""
    path = settings.signing.export_key_file
    if path is None:
        log.warning("export_not_configured", fix="hk control keygen, HK_SIGNING__EXPORT_KEY_FILE")
        raise ProblemError(ErrorCode.EXPORT_NOT_CONFIGURED)
    try:
        return FileSigner.load(path, purpose=SigningPurpose.EXPORT)
    except SigningKeyError as exc:
        log.error("export_key_unusable", reason=str(exc))
        raise ProblemError(ErrorCode.EXPORT_NOT_CONFIGURED) from None


class Metered:
    """جریانی که اندازه و SHA-256 خودش را هنگام عبور می‌شمارد."""

    def __init__(self, content: AsyncIterable[bytes]) -> None:
        self._content = content
        self._digest = hashlib.sha256()
        self.size = 0

    @property
    def sha256(self) -> bytes:
        return self._digest.digest()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self._content:
            self._digest.update(chunk)
            self.size += len(chunk)
            yield chunk


class ExportTarget(Protocol):
    async def write(self, content: AsyncIterable[bytes]) -> None:
        """همهٔ جریان را می‌نویسد یا هیچ چیزی به جا نمی‌گذارد."""


class FileTarget:
    """پروندهٔ تازهٔ خط فرمان با دسترسی 0600؛ پروندهٔ موجود هرگز جایگزین نمی‌شود."""

    def __init__(self, path: Path) -> None:
        self._path = path

    async def write(self, content: AsyncIterable[bytes]) -> None:
        partial = self._path.with_name(f".{self._path.name}.{secrets.token_hex(4)}.part")
        out = await asyncio.to_thread(_create, partial)
        try:
            with out:
                async for chunk in content:
                    if chunk:
                        await asyncio.to_thread(out.write, chunk)
                await asyncio.to_thread(_flush, out)
            await asyncio.to_thread(os.link, partial, self._path)  # برخلاف rename، نام موجود را رد می‌کند
        finally:
            await asyncio.to_thread(partial.unlink, missing_ok=True)


def _create(path: Path) -> IO[bytes]:
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb")


def _flush(out: IO[bytes]) -> None:
    out.flush()
    os.fsync(out.fileno())


EXPORTS: Final = "exports"


def export_key(tenant_id: UUID, export_id: UUID) -> str:
    return tenant_key(tenant_id, EXPORTS, f"{export_id}.hkx")


class VaultTarget:
    """ذخیره‌ساز شیء، با کلید تازهٔ همین صدور. `key_ref` به ردیف `core.tenant_export` می‌رود."""

    def __init__(self, vault: ContentVault, tenant_id: UUID, export_id: UUID) -> None:
        self._vault = vault
        self._tenant_id = tenant_id
        self._export_id = export_id
        self.object_key = export_key(tenant_id, export_id)
        self.key_ref = ""

    async def write(self, content: AsyncIterable[bytes]) -> None:
        # بازماندهٔ اجرای کشته‌شدهٔ همین کار؛ کلیدش هرگز ثبت نشد و خواندنی نیست
        await self._vault.delete(self.object_key)
        key, self.key_ref = await self._vault.new_key(self._tenant_id, self._export_id)
        await self._vault.put(
            self.object_key, content, key=key, tenant_id=self._tenant_id, attachment_id=self._export_id
        )

    async def discard(self) -> None:
        await self._vault.delete(self.object_key)
