"""قرارداد ذخیره‌ساز شیء (۰۱ §۶، ۰۲ §۵.۱۱): پیوست، خروجی و بستهٔ صادراتی. پایگاه داده فقط کلید، اندازه و sha256 را نگه
می‌دارد.

شیء تغییرناپذیر است: کلید تازه برای محتوای تازه. رمزنگاری پیوست با DEK مستأجر بالای این لایه است؛ اینجا بایت خام
می‌رود و می‌آید.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from uuid import UUID

__all__ = [
    "ObjectExistsError",
    "ObjectMissingError",
    "ObjectStat",
    "ObjectStore",
    "ObjectStoreError",
    "ObjectTooLargeError",
    "StoredObject",
    "check_key",
    "tenant_key",
]

_SEGMENT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_MAX_KEY = 512


class ObjectStoreError(RuntimeError):
    """ذخیره‌ساز در دسترس نیست یا نوشتن ناتمام ماند."""


class ObjectMissingError(ObjectStoreError):
    """شیء با این کلید وجود ندارد."""


class ObjectExistsError(ObjectStoreError):
    """کلید پیش‌تر نوشته شده است و بازنویسی خواسته نشده."""


class ObjectTooLargeError(ObjectStoreError):
    """محتوا از سقف فراخوان گذشت؛ چیزی ذخیره نشد."""


@dataclass(frozen=True, slots=True)
class StoredObject:
    """نتیجهٔ نوشتن؛ اندازه و hash از خود بایت‌های نوشته‌شده حساب می‌شوند، نه از ادعای فرستنده."""

    key: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class ObjectStat:
    key: str
    size: int
    modified_at: datetime


class ObjectStore(Protocol):
    async def put(
        self, key: str, data: bytes | AsyncIterable[bytes], *, max_bytes: int | None = None, overwrite: bool = False
    ) -> StoredObject:
        """نوشتن اتمی: خواننده یا شیء کامل را می‌بیند یا هیچ."""
        ...

    def get(self, key: str) -> AsyncIterator[bytes]: ...

    async def delete(self, key: str) -> None:
        """بی‌اثر برای شیئی که نیست، تا کار پاک‌سازی تکرارپذیر باشد."""
        ...

    async def stat(self, key: str) -> ObjectStat | None: ...

    def listing(self, prefix: str) -> AsyncIterator[ObjectStat]:
        """شیءهای زیر یک پوشه (`t/<tenant>/2026/12`)، بی ترتیب. فقط برای نگهداری: پیدا کردن شیء بی‌ردیف."""
        ...


def check_key(key: str) -> str:
    """کلید مسیر نسبی با بخش‌های سادهٔ ASCII است؛ نام پروندهٔ کاربر هرگز در کلید نیست."""
    if len(key) > _MAX_KEY or not all(_SEGMENT_RE.fullmatch(part) for part in key.split("/")):
        raise ValueError(f"invalid object key {key!r}")
    return key


def tenant_key(tenant_id: UUID, *parts: str) -> str:
    """کلید درون فضای نام مستأجر: `t/<tenant_id>/…`. پاک کردن یک مستأجر یعنی پاک کردن همین پیشوند."""
    if not parts:
        raise ValueError("an object key needs a name below the tenant prefix")
    return check_key("/".join(("t", str(tenant_id), *parts)))
