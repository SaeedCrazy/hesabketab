"""شناسهٔ ورود: موبایل، رایانامه یا نام کاربری در یک شکل یکتا (INV-IAM-03؛ ۰۲ §۵.۲ گام ۱)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from hesabketab.kernel.text import to_latin_digits

__all__ = ["LoginId", "LoginKind", "mask_login", "normalize_code", "normalize_phone", "parse_login"]

LoginKind = Literal["phone", "email", "username"]

# همان الگوهای CHECK ستون core.user_login_identifier.value
_PHONE_RE = re.compile(r"09[0-9]{9}")
_WITH_COUNTRY = 12  # «۹۸» و ده رقم
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{2,62}")
_MAX_EMAIL = 254
# جداکننده‌هایی که آدم‌ها در شماره می‌گذارند؛ نشان جهت و نیم‌فاصله از چسباندن متن فارسی می‌آید
_SEPARATORS = re.compile(r"[\s()\-.\u200c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


@dataclass(frozen=True, slots=True)
class LoginId:
    kind: LoginKind
    value: str


def normalize_phone(text: str) -> str | None:
    """`+98912…`، `0098912…`، `98912…`، `912…` و رقم فارسی یا عربی ← `0912…`؛ وگرنه None. «۹۸» بی علامت فقط در متن
    بلندتر از یک شمارهٔ ده‌رقمی کد کشور است؛ وگرنه `9812345678` خودِ شمارهٔ `0981…` است."""
    digits = _SEPARATORS.sub("", to_latin_digits(text))
    for prefix in ("+98", "0098", "98"):
        if digits.startswith(prefix) and (prefix != "98" or len(digits) >= _WITH_COUNTRY):
            digits = digits.removeprefix(prefix).removeprefix("0")
            break
    phone = digits if digits.startswith("0") else f"0{digits}"
    return phone if _PHONE_RE.fullmatch(phone) else None


def parse_login(text: str) -> LoginId | None:
    """نوع شناسه از شکل آن پیداست. متنی که هیچ‌کدام نیست None است و سرویس آن را مثل کاربر ناشناخته پاسخ می‌دهد."""
    phone = normalize_phone(text)
    if phone is not None:
        return LoginId("phone", phone)
    value = to_latin_digits(text).strip().lower()
    if len(value) <= _MAX_EMAIL and _EMAIL_RE.fullmatch(value):
        return LoginId("email", value)
    return LoginId("username", value) if _USERNAME_RE.fullmatch(value) else None


def normalize_code(text: str) -> str:
    """کد یک‌بارمصرف یا PIN همان‌طور که کاربر نوشته است: رقم فارسی و فاصله هم پذیرفته است."""
    return _SEPARATORS.sub("", to_latin_digits(text))


def mask_login(kind: LoginKind, value: str) -> str:
    """پوشاندن `partial_last4`: از شماره چهار رقم آخر و از رایانامه حرف اول و دامنه می‌ماند."""
    if kind == "phone":
        return f"****{value[-4:]}"
    name, _, domain = value.partition("@")
    return f"{name[:1]}***@{domain}" if domain else f"{name[:1]}***"
