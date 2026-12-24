"""قاعده‌های خالص هویت (۰۲ §۵.۲): قفل حساب، عامل دوم، سیاست رمز و PIN، و چرخهٔ عضویت."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection
from datetime import timedelta
from enum import StrEnum
from itertools import pairwise
from typing import Literal

from hesabketab.kernel.text import to_latin_digits

__all__ = [
    "MAX_PASSWORD",
    "MEMBERSHIP_TRANSITIONS",
    "OTP_FAILURES_PER_HOUR",
    "OTP_MAX_ATTEMPTS",
    "OTP_TTL",
    "PIN_LOCK",
    "Factor",
    "MembershipStatus",
    "PasswordProblem",
    "SecondFactor",
    "clean_password",
    "lock_after",
    "password_problem",
    "pin_is_weak",
    "pin_needs_full_login",
    "second_factors",
    "step_up_factors",
]

OTP_TTL = timedelta(seconds=120)
OTP_MAX_ATTEMPTS = 5
# سقف کد نادرست یک کاربر برای یک کار در یک ساعت، روی همهٔ challengeها با هم: گرفتن کد تازه شمارنده را صفر نمی‌کند
OTP_FAILURES_PER_HOUR = 10
PIN_LOCK = timedelta(minutes=5)
MAX_PASSWORD = 128
_FREE_FAILURES = 5
_MAX_LOCK_MINUTES = 60

Factor = Literal["pwd", "otp_sms", "totp", "recovery", "pin", "device_key"]  # core.user_session.amr
SecondFactor = Literal["totp", "recovery", "otp_sms", "password"]


def lock_after(failed_count: int) -> timedelta | None:
    """مدت قفل پس از شکست شمارهٔ `failed_count`: پنجمی ۱ دقیقه، سپس دو برابر، تا یک ساعت."""
    if failed_count < _FREE_FAILURES:
        return None
    return timedelta(minutes=min(2 ** min(failed_count - _FREE_FAILURES, 10), _MAX_LOCK_MINUTES))


def pin_needs_full_login(failed_count: int, limit: int) -> bool:
    """پس از دو دور قفل، PIN تا ورود کامل بعدی (یا PIN تازه) پذیرفته نمی‌شود."""
    return failed_count >= 2 * limit


# ---------------------------------------------------------------- عامل دوم


def second_factors(
    amr: Collection[str], *, totp: bool, recovery: bool, password: bool, phone: bool
) -> list[SecondFactor]:
    """عامل‌هایی که پس از عامل نخست پذیرفته می‌شوند. کاربری که TOTP دارد با پیامک از آن نمی‌گذرد (سرقت سیم‌کارت)، و یک
    عامل دو بار شمرده نمی‌شود."""
    if totp:
        return ["totp", "recovery"] if recovery else ["totp"]
    found: list[SecondFactor] = []
    if phone and "otp_sms" not in amr:
        found.append("otp_sms")
    if password and "pwd" not in amr:
        found.append("password")
    return found


def step_up_factors(
    amr: Collection[str], *, totp: bool, recovery: bool, password: bool, phone: bool
) -> list[SecondFactor]:
    """عامل‌های تأیید دوباره در نشست باز. عامل نخست همان ورود کافی نیست؛ اگر ورود هر دو را داشته، پیامک دوباره می‌آید."""
    first = {"pwd"} if "pwd" in amr else set(amr)
    return second_factors(first, totp=totp, recovery=recovery, password=password, phone=phone)


# ---------------------------------------------------------------- رمز و PIN


class PasswordProblem(StrEnum):
    TOO_SHORT = "too_short"
    COMMON = "common"
    PERSONAL = "personal"


def clean_password(text: str) -> str:
    """NFKC: همان رمز با صفحه‌کلید دیگری همان رمز است (NIST SP 800-63B §5.1.1.2)."""
    return unicodedata.normalize("NFKC", text)


# واژه‌های پرتکرار فهرست‌های عمومی رمز لورفته و معادل‌های فارسی‌شان؛ با رقم، نماد و جایگزینی حرف (`P@ssw0rd1`) هم شناخته
# می‌شوند. فهرست بزرگ آماده مجوز و منبع جدا می‌خواهد (ADR 0014).
_COMMON_WORDS = frozenset(
    [
        "password",
        "passwort",
        "passw0rd",
        "pass",
        "secret",
        "admin",
        "administrator",
        "root",
        "user",
        "guest",
        "login",
        "master",
        "manager",
        "welcome",
        "letmein",
        "iloveyou",
        "love",
        "lovely",
        "loveyou",
        "monkey",
        "dragon",
        "football",
        "soccer",
        "baseball",
        "basketball",
        "hockey",
        "sunshine",
        "princess",
        "shadow",
        "superman",
        "batman",
        "spiderman",
        "pokemon",
        "michael",
        "jordan",
        "ashley",
        "daniel",
        "jessica",
        "charlie",
        "andrew",
        "thomas",
        "robert",
        "matthew",
        "hunter",
        "killer",
        "trustno",
        "starwars",
        "whatever",
        "freedom",
        "flower",
        "cheese",
        "computer",
        "internet",
        "samsung",
        "google",
        "facebook",
        "telegram",
        "instagram",
        "whatsapp",
        "android",
        "iphone",
        "microsoft",
        "windows",
        "changeme",
        "default",
        "test",
        "testing",
        "temp",
        "demo",
        "sample",
        "company",
        "office",
        "finance",
        "account",
        "accounting",
        "accountant",
        "hesab",
        "hesabdar",
        "hesabketab",
        "hesabdari",
        "ketab",
        "sherkat",
        "shop",
        "store",
        "cafe",
        "market",
        "iran",
        "irani",
        "tehran",
        "esfahan",
        "isfahan",
        "shiraz",
        "tabriz",
        "mashhad",
        "ahvaz",
        "karaj",
        "qom",
        "persian",
        "parsi",
        "persepolis",
        "perspolis",
        "esteghlal",
        "teractor",
        "sepahan",
        "salam",
        "eshgh",
        "asheghetam",
        "azizam",
        "doostet",
        "khoda",
        "allah",
        "mohammad",
        "mohamad",
        "ali",
        "alireza",
        "hossein",
        "hosein",
        "hassan",
        "hasan",
        "reza",
        "mehdi",
        "mahdi",
        "amir",
        "amirali",
        "maryam",
        "fatemeh",
        "fateme",
        "zahra",
        "zeinab",
        "sara",
        "saeed",
        "saeid",
        "majid",
        "hamid",
        "ahmad",
        "mahmoud",
        "mostafa",
        "mojtaba",
        "navid",
        "omid",
        "arash",
        "sina",
        "parsa",
        "kourosh",
        "cyrus",
        "dariush",
        "رمز",
        "رمزعبور",
        "پسورد",
        "حساب",
        "حسابدار",
        "حسابداری",
        "حسابکتاب",
        "شرکت",
        "فروشگاه",
        "کافه",
        "ایران",
        "تهران",
        "اصفهان",
        "شیراز",
        "تبریز",
        "مشهد",
        "سلام",
        "عشق",
        "محمد",
        "علی",
        "حسین",
        "حسن",
        "رضا",
        "مهدی",
        "امیر",
        "مریم",
        "فاطمه",
        "زهرا",
        "پرسپولیس",
        "استقلال",
        "خدا",
    ]
)
_WORDS_LONGEST_FIRST = tuple(sorted(_COMMON_WORDS, key=len, reverse=True))
_LEET = str.maketrans({"@": "a", "4": "a", "0": "o", "1": "i", "!": "i", "3": "e", "$": "s", "5": "s", "7": "t"})
_KEYBOARD_ROWS = (
    "abcdefghijklmnopqrstuvwxyz",
    "01234567890123456789",
    "1234567890",
    "qwertyuiop",
    "asdfghjkl",
    "zxcvbnm",
    "qazwsxedcrfvtgbyhnujmikolp",
    "1q2w3e4r5t6y7u8i9o0p",
    "1qaz2wsx3edc4rfv5tgb6yhn7ujm8ik9ol0p",
)
_WALKS = tuple(walk for row in _KEYBOARD_ROWS for walk in (row, row[::-1]))
_MIN_WALK = 4
_MIN_DISTINCT = 4
_MIN_REST = 4  # آنچه پس از کنار گذاشتن بخش‌های حدس‌زدنی می‌ماند


def password_problem(typed: str, *, min_length: int, personal: Collection[str] = ()) -> PasswordProblem | None:
    """سیاست ASVS: طول، نه ترکیب حروف. رمز پرتکرار و رمزی که از موبایل یا نام کاربر ساخته شده پذیرفته نیست.

    `typed` متن خود کاربر است. طول، کوتاه‌ترِ آن و متن NFKC است: یک نویسهٔ «ﷺ» با NFKC هجده حرف می‌شود.
    """
    password = clean_password(typed)
    if min(len(typed), len(password)) < min_length:
        return PasswordProblem.TOO_SHORT
    lowered = to_latin_digits(password).lower()
    for known in personal:
        whole = known.lower().lstrip("0")
        for part in (whole, whole.partition("@")[0]):  # کل رایانامه، و نام پیش از @
            if len(part) >= _MIN_WALK and part in lowered and len(lowered.replace(part, "")) < _MIN_REST:
                return PasswordProblem.PERSONAL
    return PasswordProblem.COMMON if _is_guessable(lowered) else None


def _is_guessable(lowered: str) -> bool:
    if len(set(lowered)) < _MIN_DISTINCT:  # «aaaaaaaaaa»، «1212121212»
        return True
    for size in range(1, len(lowered) // 2 + 1):  # «abc1abc1abc1»
        if len(lowered) % size == 0 and size <= _MIN_WALK and lowered == lowered[:size] * (len(lowered) // size):
            return True
    return any(len(_rest(lowered, seen)) < _MIN_REST for seen in {lowered, lowered.translate(_LEET)})


def _rest(password: str, seen: str) -> str:
    """متن پس از حذف واژه‌های پرتکرار، گام‌های پشت‌سرهم صفحه‌کلید، سال و نماد؛ هرچه کوتاه‌تر، حدس زدنش آسان‌تر. واژه در
    `seen` (همان متن با حرف به‌جای رقم و نماد) جست‌وجو و از همان جای خود رمز برداشته می‌شود."""
    left = list(password)
    for word in _WORDS_LONGEST_FIRST:
        at = seen.find(word)
        while at != -1:
            blank = " " * len(word)
            left[at : at + len(word)] = blank
            seen = seen[:at] + blank + seen[at + len(word) :]
            at = seen.find(word)
    text = "".join(left)
    kept: list[str] = []
    for part in text.split():
        position = 0
        while position < len(part):
            length = _walk_length(part, position)
            if length < _MIN_WALK:
                kept.append(part[position])
                length = 1
            position += length
    rest = "".join(kept)
    if re.search(r"\s", text):  # رقم کنار یک واژه سال یا شماره است و چیزی به سختی حدس نمی‌افزاید
        rest = re.sub(r"\d", "", rest)
    return re.sub(r"[\W_]", "", rest)


def _walk_length(text: str, start: int) -> int:
    best = 0
    for walk in _WALKS:
        at = walk.find(text[start : start + 1])
        while at != -1:
            length = 0
            while start + length < len(text) and at + length < len(walk) and text[start + length] == walk[at + length]:
                length += 1
            best = max(best, length)
            at = walk.find(text[start : start + 1], at + 1)
    return best


def pin_is_weak(pin: str) -> bool:
    """همهٔ رقم‌ها یکی، پشت سر هم بالا یا پایین، تکرار یک جفت یا جفت‌های پیاپی (۱۱۱۱، ۱۲۳۴، ۹۸۷۶، ۱۲۱۲، ۱۱۲۲)."""

    def runs(digits: str) -> bool:
        steps = {(int(b) - int(a)) % 10 for a, b in pairwise(digits)}
        return steps <= {0} or steps <= {1} or steps <= {9}

    pair = pin[:2] * (len(pin) // 2) == pin
    doubled = pin[::2] == pin[1::2] and runs(pin[::2])
    return runs(pin) or pair or doubled


# ---------------------------------------------------------------- عضویت


class MembershipStatus(StrEnum):
    INVITED = "invited"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    REMOVED = "removed"


# همان ماشین حالت core.membership_transition_guard (INV-IAM-08)
MEMBERSHIP_TRANSITIONS: frozenset[tuple[MembershipStatus, MembershipStatus]] = frozenset(
    {
        (MembershipStatus.INVITED, MembershipStatus.ACTIVE),
        (MembershipStatus.INVITED, MembershipStatus.REMOVED),
        (MembershipStatus.ACTIVE, MembershipStatus.SUSPENDED),
        (MembershipStatus.SUSPENDED, MembershipStatus.ACTIVE),
        (MembershipStatus.ACTIVE, MembershipStatus.REMOVED),
        (MembershipStatus.SUSPENDED, MembershipStatus.REMOVED),
        (MembershipStatus.REMOVED, MembershipStatus.INVITED),
    }
)
