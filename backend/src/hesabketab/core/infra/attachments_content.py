"""محتوای پیوست: رمز هنگام رفتن به ذخیره‌ساز، باز شدن هنگام دانلود، و اسکن ضدویروس. هیچ فایلی یک‌جا در حافظه نمی‌آید.

کلید هر فایل تصادفی است و مهرشده با کلید مستأجر در `encryption_key_ref` ردیف خودش (`core.attachment` یا
`core.tenant_export`) می‌ماند؛ خود شیء بی آن ردیف خوانده نمی‌شود و پاک شدن آن ستون یعنی محتوا برای همیشه رفته است، حتی اگر
نسخه‌ای از شیء در پشتیبان باشد.
"""

from __future__ import annotations

import secrets
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from hesabketab.core.domain.attachments import FileCipher, FileDamagedError
from hesabketab.kernel.security.keys import KeyManager, KeyPurpose, SealAad, SealedBlob, UnsealError
from hesabketab.kernel.storage import ObjectStore

__all__ = ["DESTROYED", "ContentVault", "MalwareScanner", "ScanVerdict", "ScannerUnavailableError"]

DESTROYED = "destroyed"  # کلید این فایل نابود شده است
_SCHEME = "hk1:"


@dataclass(frozen=True, slots=True)
class ScanVerdict:
    status: Literal["clean", "infected"]
    engine: str
    signature_version: str | None = None
    finding: str | None = None  # نام بدافزار، نه محتوای فایل


class ScannerUnavailableError(RuntimeError):
    """اسکنر نیست یا جواب نداد؛ فایل `scan_failed` می‌ماند و بعد دوباره بررسی می‌شود."""


class MalwareScanner(Protocol):
    """درگاه ضدویروس (ClamAV در فاز ۱۱). محتوا جریانی می‌آید و پیش از پایان آن هیچ نتیجه‌ای «سالم» نیست."""

    async def scan(self, content: AsyncIterator[bytes]) -> ScanVerdict: ...


class ContentVault:
    def __init__(self, store: ObjectStore, keys: KeyManager, *, table: str = "core.attachment") -> None:
        self._store = store
        self._keys = keys
        self._table = table  # جدولی که کلید مهرشده در آن است؛ کلید ردیف جدول دیگر این‌جا باز نمی‌شود

    def _aad(self, tenant_id: UUID, attachment_id: UUID) -> SealAad:
        return SealAad(tenant_id, self._table, attachment_id, "encryption_key_ref")

    async def new_key(self, tenant_id: UUID, attachment_id: UUID) -> tuple[bytes, str]:
        """کلید تازهٔ یک فایل و شکل مهرشدهٔ آن برای ردیفش."""
        key = secrets.token_bytes(FileCipher.KEY_BYTES)
        blob = await self._keys.seal(tenant_id, KeyPurpose.GENERIC, key, self._aad(tenant_id, attachment_id))
        return key, _SCHEME + b64encode(blob.dump()).decode()

    async def put(
        self, object_key: str, content: AsyncIterable[bytes], *, key: bytes, tenant_id: UUID, attachment_id: UUID
    ) -> None:
        cipher = FileCipher(key, tenant_id=tenant_id, attachment_id=attachment_id)
        await self._store.put(object_key, _sealed(cipher, content))

    async def open(
        self, object_key: str, key_ref: str, *, tenant_id: UUID, attachment_id: UUID
    ) -> AsyncIterator[bytes]:
        """محتوای بازشده. هر تکه پس از سنجش برچسبش بیرون می‌آید؛ شیء بریده یا دست‌خورده `FileDamagedError` است."""
        if not key_ref.startswith(_SCHEME):
            raise FileDamagedError("the key of this file no longer exists")
        try:
            blob = SealedBlob.load(b64decode(key_ref.removeprefix(_SCHEME), validate=True))
        except (Base64Error, UnsealError) as exc:
            raise FileDamagedError("the key of this file is not readable") from exc
        key = await self._keys.unseal(tenant_id, KeyPurpose.GENERIC, blob, self._aad(tenant_id, attachment_id))
        cipher = FileCipher(key, tenant_id=tenant_id, attachment_id=attachment_id)
        async for segment in _opened(cipher, self._store.get(object_key)):
            yield segment

    async def delete(self, object_key: str) -> None:
        await self._store.delete(object_key)


async def _segments(content: AsyncIterable[bytes], size: int) -> AsyncIterator[tuple[int, bytes, bool]]:
    """شماره، تکه و «آیا آخرین است». تکهٔ آخر تا پایان جریان نگه داشته می‌شود، چون فقط آن‌جا آخر بودنش معلوم است."""
    held, index = bytearray(), 0
    async for chunk in content:
        held += chunk
        while len(held) > size:
            segment = bytes(held[:size])
            del held[:size]
            yield index, segment, False
            index += 1
    yield index, bytes(held), True


async def _sealed(cipher: FileCipher, content: AsyncIterable[bytes]) -> AsyncIterator[bytes]:
    async for index, segment, last in _segments(content, FileCipher.SEGMENT):
        yield cipher.seal(index, segment, last=last)


async def _opened(cipher: FileCipher, stored: AsyncIterable[bytes]) -> AsyncIterator[bytes]:
    async for index, sealed, last in _segments(stored, FileCipher.SEALED):
        yield cipher.open(index, sealed, last=last)
