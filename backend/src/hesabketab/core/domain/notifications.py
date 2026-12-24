"""قاعده‌های اعلان، بی پایگاه داده (۰۲ §۵.۱۳): متن قالب، انتخاب کانال، شمار بخش پیامک و سقف اعتبار."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from zoneinfo import ZoneInfo

from hesabketab.core.domain.messages import Phrase
from hesabketab.kernel.canonical import decimal_text
from hesabketab.kernel.money import Money
from hesabketab.kernel.text import group_digits, to_persian_digits
from hesabketab.kernel.time.clock import TEHRAN, utc_iso
from hesabketab.kernel.time.jalali import to_jalali

__all__ = [
    "CREDIT_KEY",
    "PARTS_KEY",
    "Channel",
    "ParamValue",
    "SmsCredit",
    "SmsPartLimits",
    "TemplateFaultError",
    "channels_for",
    "check_template",
    "render",
    "sms_parts",
    "stored_param",
]

CREDIT_KEY = "credit.sms_parts"  # سقف تجمعی در حالت مطلوب (۰۹ D-P14)
# شمار بخش‌های رزروشدهٔ پیامک در `params` می‌ماند؛ متغیر قالب هرگز با زیرخط آغاز نمی‌شود
PARTS_KEY = "_sms_parts"
FA = "fa-IR"
_ZONE = ZoneInfo(TEHRAN)
_VARIABLE = re.compile(r"\{([a-z][a-z0-9_]*)\}")
_INSTANT = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}(:?\d{2})?)")
_RIAL, _TOMAN_IN_RIALS = "IRR", Decimal(10)
_UNITS = {("IRR", FA): "ریال", ("IRT", FA): "تومان", ("IRR", "en-US"): "IRR", ("IRT", "en-US"): "Toman"}
_LAST_WARNING = 95  # درصد؛ هشدار دوم ثابت است (D3-5)

type ParamValue = str | int | Decimal | date | datetime | Money | Phrase


class DisplayUnit(StrEnum):
    IRR = "IRR"
    IRT = "IRT"


class Locale(StrEnum):
    FA = "fa-IR"
    EN = "en-US"


class Channel(StrEnum):
    IN_APP = "in_app"
    SMS = "sms"
    EMAIL = "email"


class TemplateFaultError(ValueError):
    """متن قالب نامی دارد که قالب آن را نمی‌شناسد، یا آکولاد باز مانده است."""


def check_template(body: str, variables: Collection[str]) -> None:
    unknown = sorted({name for name in _VARIABLE.findall(body) if name not in variables})
    if unknown:
        raise TemplateFaultError(f"unknown variables: {', '.join(unknown)}")
    if re.search(r"[{}]", _VARIABLE.sub("", body)):
        raise TemplateFaultError("a brace does not belong to a variable")


def render(
    body: str,
    params: Mapping[str, ParamValue],
    variables: Collection[str],
    *,
    locale: str,
    unit: DisplayUnit = DisplayUnit.IRR,
) -> str:
    """فقط `{نام}` با متغیر مجاز پر می‌شود و مقدار دوباره خوانده نمی‌شود. در فارسی همهٔ رقم‌ها فارسی‌اند، جز متنی که
    حرف لاتین دارد (نشانی و کد)؛ عوض کردن رقم آن را خراب می‌کند."""

    def value_of(match: re.Match[str]) -> str:
        name = match[1]
        if name not in variables or name not in params:
            raise TemplateFaultError(f"nothing fills {{{name}}}")
        return _shown(params[name], locale, unit)

    return _VARIABLE.sub(value_of, body)


def _shown(value: ParamValue, locale: str, unit: DisplayUnit) -> str:
    if isinstance(value, Phrase):
        return value.say(locale)
    if isinstance(value, str):
        text = _instant_in(value, locale)
        if text is None:
            return value if locale != FA or re.search(r"[A-Za-z]", value) else to_persian_digits(value)
    elif isinstance(value, Money):
        text = _money(value, locale, unit)
    elif isinstance(value, datetime):
        text = _moment(value, locale)
    elif isinstance(value, date):
        text = _day(value, locale)
    else:
        text = _number(Decimal(value), locale)
    return to_persian_digits(text) if locale == FA else text


def _instant_in(value: str, locale: str) -> str | None:
    """لحظه‌ای که تریگر پایگاه داده به شکل متن نوشته است. متنی که فقط شبیه تاریخ است همان‌طور که هست نشان داده می‌شود."""
    if not _INSTANT.fullmatch(value):
        return None
    try:
        return _moment(datetime.fromisoformat(value), locale)
    except (ValueError, OverflowError):
        return None


def _moment(value: datetime, locale: str) -> str:
    local = value.astimezone(_ZONE)
    return f"{_day(local.date(), locale)} {local:%H:%M}"


def _day(value: date, locale: str) -> str:
    return to_jalali(value).isoformat().replace("-", "/") if locale == FA else value.isoformat()


def _number(value: Decimal, locale: str) -> str:
    text = group_digits(decimal_text(value))
    return text.replace(",", "٬").replace(".", "٫") if locale == FA else text


def _money(value: Money, locale: str, unit: DisplayUnit) -> str:
    if value.currency != _RIAL:
        return f"{_number(value.amount, locale)} {value.currency}"
    amount = value.amount / _TOMAN_IN_RIALS if unit is DisplayUnit.IRT else value.amount
    return f"{_number(amount, locale)} {_UNITS[unit, locale]}"


def stored_param(value: ParamValue) -> str:
    """شکل متنی پارامتر در `core.notification.params`."""
    match value:
        case Money():
            return f"{decimal_text(value.amount)} {value.currency}"
        case datetime():
            return utc_iso(value)
        case date():
            return value.isoformat()
        case int() | Decimal():
            return decimal_text(Decimal(value))
        case Phrase():
            return value.code
        case str():
            return value


def channels_for(
    *,
    offered: Collection[Channel],
    default: Collection[Channel],
    mandatory: bool,
    chosen: Mapping[Channel, bool],
    asked: Collection[Channel] | None = None,
) -> tuple[Channel, ...]:
    """کانال‌های یک گیرنده. `offered` یعنی قالب و فرستنده دارد. در دستهٔ اجباری کانال پیش‌فرض خاموش نمی‌شود
    (INV-NTF-01)؛ انتخاب کاربر فقط چیزی به آن می‌افزاید."""

    def wanted(channel: Channel) -> bool:
        if mandatory and channel in default:
            return True
        return chosen.get(channel, channel in default)

    return tuple(c for c in Channel if c in offered and (asked is None or c in asked) and wanted(c))


# ---------------------------------------------------------------- پیامک


@dataclass(frozen=True, slots=True)
class SmsPartLimits:
    """نویسهٔ هر بخش پیام فارسی؛ سرویس‌دهنده‌ها کمی فرق دارند (۰۹ D-P15)."""

    single: int = 70
    multi: int = 67


_ASCII_LIMITS = SmsPartLimits(160, 153)
_DOUBLE_IN_ASCII = frozenset("^{}\\[~]|")  # در الفبای پیش‌فرض GSM دو جا می‌گیرند
_NOT_IN_GSM = frozenset("`")


def sms_parts(text: str, limits: SmsPartLimits) -> int:
    """شمار بخشی که سرویس‌دهنده پولش را می‌گیرد. پیام فارسی UCS-2 است و نویسهٔ بیرون از صفحهٔ پایه دو جا می‌گیرد."""
    if text.isascii() and not _NOT_IN_GSM & set(text):
        length = len(text) + sum(c in _DOUBLE_IN_ASCII for c in text)
        limits = _ASCII_LIMITS
    else:
        length = len(text.encode("utf-16-le")) // 2
    return 1 if length <= limits.single else -(-length // limits.multi)


@dataclass(frozen=True, slots=True)
class SmsCredit:
    """اعتبار پیامک خط پلتفرم. `cap=None`: نصبی که پیامکش را خود مشتری می‌خرد و سقفی ندارد."""

    cap: int | None
    used: int
    document: int = 0  # نسخهٔ سند حالت مطلوب؛ هر هشدار در هر سند یک بار است

    def allows(self, parts: int) -> bool:
        return self.cap is None or self.used + parts <= self.cap

    @property
    def remaining(self) -> int | None:
        return None if self.cap is None else max(self.cap - self.used, 0)

    @property
    def percent(self) -> int:
        """درصد مصرف، رو به پایین."""
        if self.cap is None:
            return 0
        return min(self.used * 100 // self.cap, 100) if self.cap > 0 else 100

    def warning(self, first: int) -> int | None:
        """بالاترین آستانه‌ای که مصرف از آن گذشته است: ۹۵ یا تنظیم کسب‌وکار."""
        reached = [
            threshold for threshold in (first, _LAST_WARNING) if self.cap is not None and self.percent >= threshold
        ]
        return max(reached, default=None)
