"""کلید و امضای دستگاه (D-05): Ed25519 یا ECDSA P-256، با کلید خصوصی‌ای که از دستگاه بیرون نمی‌آید."""

from __future__ import annotations

import base64
import binascii
from typing import Literal

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ec import ECDSA, SECP256R1, EllipticCurvePublicKey
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.hashes import SHA256

__all__ = [
    "DeviceKind",
    "KeyAlg",
    "decode_base64url",
    "is_device_key",
    "is_signed",
    "login_message",
]

DeviceKind = Literal["pos", "windows", "android", "browser"]
KeyAlg = Literal["ed25519", "ecdsa_p256"]
_P1363_SIZE = 64  # امضای WebCrypto: r و s پشت سر هم، هر کدام ۳۲ بایت
# کلید دستگاه بستهٔ فروش آفلاین را هم امضا می‌کند؛ پیشوند نمی‌گذارد challenge به جای چیز دیگری امضا گرفته شود
_LOGIN_PREFIX = b"hk-device-login-v1:"


def login_message(challenge: str) -> bytes:
    return _LOGIN_PREFIX + challenge.encode()


def decode_base64url(value: str) -> bytes | None:
    """با یا بی `=`؛ نویسهٔ بیگانه پذیرفته نمی‌شود."""
    try:
        return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return None


def is_device_key(alg: str, key: bytes) -> bool:
    """کلید واقعی روی منحنی است؛ کلید خراب ثبت نمی‌شود، چون بعد عوض‌شدنی نیست."""
    try:
        _public_key(alg, key)
    except ValueError:
        return False
    return True


def is_signed(alg: str, key: bytes, message: bytes, signature: bytes) -> bool:
    try:
        public = _public_key(alg, key)
        if isinstance(public, Ed25519PublicKey):
            public.verify(signature, message)
        else:
            public.verify(_der(signature), message, ECDSA(SHA256()))
    except (InvalidSignature, ValueError):
        return False
    return True


def _public_key(alg: str, key: bytes) -> Ed25519PublicKey | EllipticCurvePublicKey:
    if alg == "ed25519":
        return Ed25519PublicKey.from_public_bytes(key)
    if alg == "ecdsa_p256":
        return EllipticCurvePublicKey.from_encoded_point(SECP256R1(), key)
    raise ValueError(alg)


def _der(signature: bytes) -> bytes:
    if len(signature) != _P1363_SIZE:
        return signature
    half = _P1363_SIZE // 2
    return encode_dss_signature(int.from_bytes(signature[:half]), int.from_bytes(signature[half:]))
