"""شناسهٔ UUIDv7 (RFC 9562) در پایتون.

کلیدهای اصلی را پایگاه داده با `uuidv7()` می‌سازد؛ این تابع برای شناسه‌ای است که پیش از درج لازم است (شناسهٔ درخواست،
شناسهٔ رویداد outbox که همان `webhook-id` است، شناسهٔ سندی که سطرهایش در همان دستور درج می‌شوند).
"""

from __future__ import annotations

import os
import time
import uuid

__all__ = ["uuid7"]


def uuid7() -> uuid.UUID:
    """UUIDv7: ۴۸ بیت میلی‌ثانیهٔ یونیکس + بیت‌های تصادفی."""
    millis = time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")
    value = (millis & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76  # version
    value |= ((rand >> 62) & 0xFFF) << 64  # rand_a (۱۲ بیت)
    value |= 0b10 << 62  # variant
    value |= rand & ((1 << 62) - 1)  # rand_b (۶۲ بیت)
    return uuid.UUID(int=value)
