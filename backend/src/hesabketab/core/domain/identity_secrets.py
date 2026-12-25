"""رازهای هویت (۰۲ D-03 تا D-05): توکن کدر، بلیت مهرشده، کد یک‌بارمصرف، TOTP، کد بازیابی و hash رمز.

هیچ تابعی این‌جا چیزی ذخیره یا لاگ نمی‌کند. آنچه به پایگاه داده می‌رود فقط hash است (INV-IAM-04، INV-IAM-05).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import quote
from uuid import UUID

from argon2 import PasswordHasher as Argon2
from argon2 import Type
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

__all__ = [
    "DEVICE",
    "ENROLLMENT_CODE",
    "HANDOFF",
    "INVITATION",
    "RECOVERY_CODES",
    "SESSION",
    "SUPPORT",
    "TOTP_PERIOD_S",
    "PasswordHashes",
    "ServerSecrets",
    "base32_code",
    "canonical_base32",
    "new_api_key",
    "new_token",
    "otpauth_uri",
    "sha256",
    "split_api_key",
    "token_matches",
    "totp_code",
    "totp_step",
]

# پیشوند نوع توکن: توکن تحویل یا دعوت هرگز به‌جای نشست پذیرفته نمی‌شود، و ابزار جست‌وجوی راز آن را می‌شناسد
SESSION = "hks"
DEVICE = "hkd"
HANDOFF = "hkh"
INVITATION = "hki"
SUPPORT = "hkp"
_TOKEN_RE = re.compile(r"(hk[sdhip])\.[A-Za-z0-9_-]{43}")

RECOVERY_CODES = 10
ENROLLMENT_CODE = 80  # بیت
TOTP_PERIOD_S = 30
_TOTP_DIGITS = 6
_NONCE, _TAG = 12, 16  # AES-GCM
_OTP_DIGITS = 6
_BASE32 = "abcdefghijklmnopqrstuvwxyz234567"
_API_KEY_RE = re.compile(r"(hk_[a-z]{2,10}_[a-z2-7]{16})_([a-z2-7]{52})")


def new_token(kind: str) -> str:
    """توکن کدر ۲۵۶ بیتی."""
    return f"{kind}.{secrets.token_urlsafe(32)}"


def token_matches(kind: str, token: str) -> bool:
    match = _TOKEN_RE.fullmatch(token)
    return match is not None and match[1] == kind


def sha256(value: str) -> bytes:
    """hash راز پرآنتروپی (۸۰ بیت به بالا). رمز، PIN و کد کوتاه هرگز از این راه نمی‌روند."""
    return hashlib.sha256(value.encode()).digest()


def base32_code(bits: int) -> str:
    """کدی که آدم می‌نویسد: base32 کوچک در گروه‌های چهارتایی، بی `0`، `1` و `8` که با حرف اشتباه می‌شوند."""
    raw = "".join(secrets.choice(_BASE32) for _ in range(-(-bits // 5)))
    return "-".join(raw[i : i + 4] for i in range(0, len(raw), 4))


def canonical_base32(text: str) -> str:
    """همان کد پس از حذف خط تیره، فاصله و حرف بزرگ؛ hash از این شکل است."""
    return re.sub(r"[\s-]", "", text).lower()


def new_api_key(environment: str) -> tuple[str, str]:
    """(پیشوند آشکار، کلید کامل). پیشوند فقط برای پیدا کردن ردیف است و راز ۲۵۶ بیت جداست."""
    prefix = f"hk_{environment}_{''.join(secrets.choice(_BASE32) for _ in range(16))}"
    secret = base64.b32encode(secrets.token_bytes(32)).decode().rstrip("=").lower()
    return prefix, f"{prefix}_{secret}"


def split_api_key(key: str) -> tuple[str, str] | None:
    match = _API_KEY_RE.fullmatch(key)
    return (match[1], match[2]) if match else None


# ---------------------------------------------------------------- کلید سرور


class ServerSecrets:
    """سه کلید جدا از یک راز سرور که میان همهٔ workerها یکی است؛ هیچ‌کدام در پایگاه داده نیست.

    - بلیت: AES-256-GCM. محتوا (شناسهٔ کاربر، گام بعدی ورود) برای کلاینت خوانا نیست، پس بلیت کاربر ناشناخته هم با بلیت
      واقعی فرقی ندارد.
    - کد یک‌بارمصرف: `HMAC-SHA256(key, challenge_id ‖ code)`؛ شش رقم بی کلید در یک چشم به هم زدن پیدا می‌شد.
    - نشان شناسهٔ ورود: HMAC تا شمارهٔ موبایل از روی `auth_event` بازیابی نشود.
    """

    def __init__(self, root: bytes) -> None:
        self._tickets = AESGCM(_derive(root, b"ticket"))
        self._otp = _derive(root, b"otp")
        self._hint = _derive(root, b"login-hint")

    def seal_ticket(self, kind: str, claims: Mapping[str, Any], expires_at: datetime) -> str:
        nonce = secrets.token_bytes(_NONCE)
        body = json.dumps({**claims, "exp": expires_at.timestamp()}, separators=(",", ":")).encode()
        # طول بلیت دربارهٔ محتوا چیزی نمی‌گوید
        body += b" " * (-len(body) % 64)
        return _b64(nonce + self._tickets.encrypt(nonce, body, kind.encode()))

    def open_ticket(self, kind: str, ticket: str, now: datetime) -> dict[str, Any] | None:
        """None: دست‌خورده، از نوع دیگر یا منقضی. تفاوتشان به کلاینت گفته نمی‌شود."""
        raw = _unb64(ticket)
        if raw is None or len(raw) <= _NONCE + _TAG:
            return None
        try:
            claims = json.loads(self._tickets.decrypt(raw[:_NONCE], raw[_NONCE:], kind.encode()))
        except (InvalidTag, ValueError):
            return None
        return claims if isinstance(claims, dict) and claims["exp"] > now.timestamp() else None

    def new_otp(self) -> str:
        return f"{secrets.randbelow(10**_OTP_DIGITS):0{_OTP_DIGITS}d}"

    def otp_hash(self, challenge_id: UUID, code: str) -> bytes:
        return hmac.digest(self._otp, challenge_id.bytes + code.encode(), "sha256")

    def login_hint(self, login: str) -> bytes:
        return hmac.digest(self._hint, login.encode("utf-8", "surrogatepass"), "sha256")


def _derive(root: bytes, purpose: bytes) -> bytes:
    return HKDF(algorithm=SHA256(), length=32, salt=None, info=b"hk:identity:" + purpose + b":v1").derive(root)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _unb64(text: str) -> bytes | None:
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return None


# ---------------------------------------------------------------- TOTP (RFC 6238، SHA-1، شش رقم، ۳۰ ثانیه)


def totp_code(secret: bytes, step: int) -> str:
    digest = hmac.digest(secret, step.to_bytes(8, "big"), "sha1")
    offset = digest[-1] & 0x0F
    number = int.from_bytes(digest[offset : offset + 4], "big") & 0x7FFF_FFFF
    return f"{number % 10**_TOTP_DIGITS:0{_TOTP_DIGITS}d}"


def totp_step(secret: bytes, code: str, now: datetime, *, after: int | None) -> int | None:
    """گامی که کد مال آن است (گام جاری و یکی در هر سو)، یا None. گامی که پیش‌تر پذیرفته شده یا کهنه‌تر از آن است دوباره
    پذیرفته نمی‌شود (RFC 6238 §5.2). هر سه گام همیشه سنجیده می‌شوند تا زمان پاسخ جای کد را نگوید."""
    current = int(now.timestamp()) // TOTP_PERIOD_S
    found: int | None = None
    for step in (current - 1, current, current + 1):
        same = hmac.compare_digest(totp_code(secret, step).encode(), code.encode("utf-8", "surrogatepass"))
        if same and (after is None or step > after):
            found = step
    return found


def otpauth_uri(secret: bytes, account: str, issuer: str) -> str:
    """نشانی QR برنامهٔ رمزساز؛ حساب و صادرکننده percent-encode می‌شوند."""
    key = base64.b32encode(secret).decode().rstrip("=")
    label = f"{quote(issuer, safe='')}:{quote(account, safe='')}"
    return f"otpauth://totp/{label}?secret={key}&issuer={quote(issuer, safe='')}&algorithm=SHA1&digits=6&period=30"


# ---------------------------------------------------------------- رمز و PIN


class PasswordHashes:
    """Argon2id با m=64MiB، t=3، p=1 (۰۲ D-04). بی pepper، تا hash در جابه‌جایی میان نصب‌ها معتبر بماند."""

    def __init__(self, *, memory_kib: int = 64 * 1024, time_cost: int = 3) -> None:
        self._argon2 = Argon2(time_cost=time_cost, memory_cost=memory_kib, parallelism=1, type=Type.ID)
        self._dummy = self._argon2.hash(secrets.token_urlsafe(16))

    def hash(self, secret: str) -> str:
        return self._argon2.hash(_password_bytes(secret))

    def verify(self, stored: str | None, secret: str) -> bool:
        """بی hash ذخیره‌شده هم همان کار را می‌کند و False می‌دهد: زمان پاسخ نمی‌گوید کاربر وجود دارد یا نه."""
        try:
            self._argon2.verify(stored or self._dummy, _password_bytes(secret))
        except (VerificationError, InvalidHashError):
            return False
        return stored is not None

    def needs_rehash(self, stored: str) -> bool:
        return self._argon2.check_needs_rehash(stored)


def _password_bytes(secret: str) -> bytes:
    return secret.encode("utf-8", "surrogatepass")
