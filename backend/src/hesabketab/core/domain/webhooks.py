"""قاعده‌های خالص webhook (۰۱ §۵-۱۰، INV-API-10؛ ADR 0015 §۸): امضا، بدنه، جدول تکرار و نشانی.

امضا طبق مشخصهٔ Standard Webhooks است؛ کتابخانه‌های آمادهٔ گیرنده در همهٔ زبان‌ها همین را می‌سنجند.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from base64 import b64encode
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from hesabketab.kernel.canonical import canonical_json

__all__ = [
    "API_VERSION",
    "FAILING_LIMIT",
    "HIDDEN_PATH",
    "MAX_ATTEMPTS",
    "ROTATION_OVERLAP",
    "ROUND",
    "SECRET_BYTES",
    "event_body",
    "new_secret",
    "next_wait",
    "shown_address",
    "shown_host",
    "shown_secret",
    "signed_headers",
]

API_VERSION = "2026-12"  # شکل بدنه؛ تغییر ناسازگار نسخهٔ تازه می‌گیرد و endpointهای پیشین روی نسخهٔ خود می‌مانند
SECRET_BYTES = 32
ROTATION_OVERLAP = timedelta(hours=24)  # گیرنده این مدت با راز پیشین هم می‌سنجد
FAILING_LIMIT = timedelta(days=7)
_DAY = timedelta(days=1)
_WAITS = (
    timedelta(minutes=1),
    timedelta(minutes=5),
    timedelta(minutes=30),
    timedelta(hours=2),
    timedelta(hours=6),
    timedelta(hours=12),
    _DAY,
)


def next_wait(attempts: int) -> timedelta | None:
    """فاصله تا تلاش بعدی پس از `attempts` تلاش ناموفق، یا None وقتی هفت روز پر شده است."""
    waits = [_WAITS[min(n, len(_WAITS) - 1)] for n in range(attempts)]
    return waits[-1] if sum(waits, timedelta()) <= FAILING_LIMIT else None


MAX_ATTEMPTS = next(n for n in range(1, 100) if next_wait(n) is None)
# کمترین فاصلهٔ نخستین و آخرین تلاش یک پیام؛ سه ساعت و نیم از هفت روز کمتر است
ROUND = sum((next_wait(n) or timedelta() for n in range(1, MAX_ATTEMPTS)), timedelta())
HIDDEN_PATH = "/***"


def new_secret() -> bytes:
    return secrets.token_bytes(SECRET_BYTES)


def shown_secret(secret: bytes) -> str:
    """شکلی که یک بار به مشتری نشان داده می‌شود و کتابخانه‌های Standard Webhooks می‌پذیرند."""
    return "whsec_" + b64encode(secret).decode()


def shown_address(url: str) -> str:
    """نشانی بی مسیر و پارامتر: بعضی سرویس‌ها کلید را در همان‌ها می‌گذارند."""
    parts = urlsplit(url)
    if parts.path in {"", "/"} and not parts.query and not parts.fragment:
        return url
    return f"{parts.scheme}://{parts.netloc}{HIDDEN_PATH}"


def shown_host(url: str) -> str:
    """نام مقصد برای متن اعلان."""
    return urlsplit(url).hostname or ""


def signed_headers(message_id: str, at: datetime, body: bytes, keys: Sequence[bytes]) -> dict[str, str]:
    """سرآیندهای یک تلاش. زمان هر تلاش تازه است تا گیرنده پیام کهنهٔ بازپخش‌شده را رد کند؛ شناسه همان می‌ماند."""
    stamp = str(int(at.timestamp()))
    signed = f"{message_id}.{stamp}.".encode() + body
    signatures = [f"v1,{b64encode(hmac.digest(key, signed, hashlib.sha256)).decode()}" for key in keys]
    return {
        "Content-Type": "application/json",
        "webhook-id": message_id,
        "webhook-timestamp": stamp,
        "webhook-signature": " ".join(signatures),
    }


def event_body(
    *,
    id: UUID,
    type: str,
    api_version: str,
    created_at: datetime,
    tenant_id: UUID,
    company_id: UUID | None,
    data: Mapping[str, Any],
) -> bytes:
    """رویداد نازک: شناسه‌ها و چند فیلد کلیدی. در هر تکرار بایت‌به‌بایت همان است."""
    return canonical_json(
        {
            "id": id,
            "type": type,
            "api_version": api_version,
            "created_at": created_at.astimezone(UTC),
            "tenant_id": tenant_id,
            "company_id": company_id,
            "data": dict(data),
        }
    ).encode()
