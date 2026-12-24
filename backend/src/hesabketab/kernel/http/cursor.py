"""cursor امضاشدهٔ فهرست‌ها (۰۱ §۵-۹): `base64url(json) + "." + base64url(HMAC-SHA256[:16])`.

`s` اثر انگشت مستأجر، مسیر، مرتب‌سازی و فیلتر است؛ پس cursor یک فهرست در فهرست یا مستأجر دیگر کار نمی‌کند.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from collections.abc import Sequence
from typing import Any

from pydantic import TypeAdapter, ValidationError

from hesabketab.kernel.canonical import jcs, json_ready
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

__all__ = ["MAX_CURSOR", "decode_cursor", "encode_cursor", "fingerprint"]

# چهار کلید متنی ۳۰۰ نویسه‌ای با چهار بایت برای هر نویسه: 4 × 300 × 4 بایت و سربار، پس از base64 کمتر از ۷ هزار نویسه
MAX_CURSOR = 8192
_VERSION = 1
_MAC_BYTES = 16


def fingerprint(*parts: Any) -> str:
    return hashlib.sha256(jcs(list(parts))).hexdigest()[:32]


def encode_cursor(key: bytes, scope: str, values: Sequence[Any]) -> str:
    """`values` کلیدهای مرتب‌سازی آخرین ردیف‌اند و آخری `id` است."""
    *keys, row_id = [json_ready(v) for v in values]
    content = {"v": _VERSION, "s": scope, "k": keys, "id": row_id}
    payload = _b64(json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode())
    cursor = f"{payload}.{_b64(_mac(key, payload))}"
    if len(cursor) > MAX_CURSOR:  # صفحهٔ بعد را خودمان رد می‌کردیم؛ خطا همین‌جا دیده شود، نه نزد کاربر
        raise RuntimeError("a sort key is too long for a cursor: sort by a bounded column")
    return cursor


def decode_cursor(key: bytes, scope: str, cursor: str, types: Sequence[TypeAdapter[Any]]) -> tuple[Any, ...]:
    """مقدارهای Python کلیدها. امضا پیش از خواندن محتوا سنجیده می‌شود."""
    payload, _, mac = cursor.partition(".")
    # متن امضا سنجیده می‌شود، نه بایت‌های آن: چهار بیت آخر base64 به بایتی نمی‌رسد و چند متن یک امضا می‌شدند
    if not hmac.compare_digest(_b64(_mac(key, payload)).encode(), mac.encode("utf-8", "surrogatepass")):
        raise ProblemError(ErrorCode.PAGINATION_CURSOR_INVALID)
    content = json.loads(_unb64(payload))
    if content["v"] != _VERSION:
        raise ProblemError(ErrorCode.PAGINATION_CURSOR_INVALID)
    values = [*content["k"], content["id"]]
    if content["s"] != scope or len(values) != len(types):
        raise ProblemError(ErrorCode.PAGINATION_CURSOR_MISMATCH)
    try:
        return tuple(adapter.validate_python(v) for adapter, v in zip(types, values, strict=True))
    except ValidationError as exc:  # نوع ستون میان دو نسخهٔ برنامه عوض شده است
        raise ProblemError(ErrorCode.PAGINATION_CURSOR_INVALID) from exc


def _mac(key: bytes, payload: str) -> bytes:
    return hmac.digest(key, payload.encode("utf-8", "surrogatepass"), "sha256")[:_MAC_BYTES]


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    try:
        return base64.b64decode(text.encode("ascii") + b"=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, UnicodeEncodeError):
        raise ProblemError(ErrorCode.PAGINATION_CURSOR_INVALID) from None
