"""قاعده‌های شماره‌گذاری بی پایگاه داده (۰۲ §۵.۸): الگو، کلید دوره و متن شماره.

پایگاه داده خود عدد را می‌دهد (`core.number_next`)؛ این‌جا هر چه به تقویم جلالی و کدها وابسته است پیش از آن حساب می‌شود.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from uuid import UUID

from hesabketab.kernel.time.jalali import period_keys, to_jalali

__all__ = [
    "MAX_FORMATTED",
    "MAX_VALUE",
    "PREFIX_PATTERN",
    "Allocation",
    "Codes",
    "ResetPolicy",
    "SeriesScope",
    "bake_pattern",
    "formatted_matches",
    "issued_text_regex",
    "pattern_problem",
    "period_key",
    "period_matches",
    "render_number",
    "render_template",
    "tokens_of",
]

MAX_PATTERN = 80
MAX_FORMATTED = 100
MAX_VALUE = 10**15 - 1  # بلندترین شمارهٔ معقول؛ درستی طول متن شماره با همین سنجیده می‌شود
_MAX_FISCAL_LABEL = 20
# همان CHECK ستون `core.number_series.prefix`: نویسهٔ ASCII دیدنی جز آکولاد، و حرف فارسی و عربی
PREFIX_PATTERN = "^[!-z|~\u0621-\u063a\u0641-\u064a\u0671-\u06d3]{0,20}$"
_SEQ_RE = re.compile(r"\{seq(?::([1-9][0-9]?))?\}")
_TOKEN_RE = re.compile(r"\{(prefix|company|branch|device|fy|jy|jy2|jm|gy)\}")
_PART_RE = re.compile(r"(\{[a-z0-9:]+\})")
_DATE_TOKEN_RE = re.compile(r"\{(?:fy|jy|jy2|jm|gy)\}")
_FY_KEY_RE = re.compile(r"fy:[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_JY_KEY_RE = re.compile(r"jy:([0-9]{4})")
_JM_KEY_RE = re.compile(r"jm:([0-9]{4})-(0[1-9]|1[0-2])")


class SeriesScope(StrEnum):
    COMPANY = "company"
    BRANCH = "branch"
    DEVICE = "device"


class Allocation(StrEnum):
    SERVER = "server"  # شمارهٔ بعدی در تراکنش ثبت سند
    DEVICE = "device"  # صندوق آفلاین خودش می‌شمارد
    RESERVED_RANGES = "reserved_ranges"  # بازه‌ای از یک سری پیوسته به دستگاه داده می‌شود


class ResetPolicy(StrEnum):
    NEVER = "never"
    FISCAL_YEAR = "fiscal_year"
    JALALI_YEAR = "jalali_year"
    JALALI_MONTH = "jalali_month"


@dataclass(frozen=True, slots=True)
class Codes:
    """مقدار توکن‌های ثابت یک سری."""

    prefix: str
    company: str
    branch: str | None = None


def tokens_of(pattern: str) -> frozenset[str]:
    return frozenset(_TOKEN_RE.findall(pattern))


def pattern_problem(pattern: str, scope: SeriesScope, codes: Codes) -> bool:
    """آیا الگو پذیرفته نیست؟ همان CHECKهای جدول، و سه قاعده که فقط این‌جا دیده می‌شود:

    - توکنی که سری مقدارش را ندارد (`{branch}` در سری شرکت، `{device}` بیرون از سری دستگاه) هنگام ثبت سند خطا می‌داد.
    - بلندترین شمارهٔ ممکن از سقف `core.number_issued.formatted` بلندتر نمی‌شود.
    - در سری دستگاه، پیش از `{seq}` نویسه‌ای جز رقم است؛ وگرنه «K1» با ۱ و «K» با ۱۱ هر دو `K11` چاپ می‌کردند.
    """
    if not 1 <= len(pattern) <= MAX_PATTERN or len(_SEQ_RE.findall(pattern)) != 1 or not pattern.isprintable():
        return True
    if any(c.isdigit() and not c.isascii() for c in pattern):  # شماره با رقم لاتین ذخیره می‌شود
        return True
    if re.search(r"[{}]", _TOKEN_RE.sub("", _SEQ_RE.sub("", pattern))):
        return True
    tokens = tokens_of(pattern)
    if "device" in tokens or ("branch" in tokens and codes.branch is None):
        return True
    if scope is SeriesScope.DEVICE:
        lead = _DATE_TOKEN_RE.sub("", _SEQ_RE.split(pattern)[0]).replace("{company}", "")
        lead = lead.replace("{prefix}", codes.prefix).replace("{branch}", codes.branch or "")
        before = _SEQ_RE.split(pattern)[0]
        if not any(c.isalnum() for c in lead) or not before or before[-1] == "}" or before[-1].isdigit():
            return True
    longest = _fill(pattern, codes, dict.fromkeys(("fy", "jy", "jy2", "jm", "gy"), "9" * _MAX_FISCAL_LABEL))
    return len(render_number(longest, MAX_VALUE)) > MAX_FORMATTED


def bake_pattern(pattern: str, codes: Codes, device_code: str | None) -> str:
    """کدهای ثابت را درون الگوی سری‌ای می‌نشاند که دستگاه آفلاین چاپش می‌کند.

    یکتایی شمارهٔ چاپی دو صندوق را نمایهٔ `number_series_device_pattern_uniq` روی خود الگو نگه می‌دارد؛ با توکن خام
    `{device}` همهٔ صندوق‌ها یک الگو داشتند و با `{prefix}` دو الگوی متفاوت یک شماره می‌ساختند. عوض شدن کد شعبه هم
    الگویی را که دستگاه با خود دارد عوض نمی‌کند.
    """
    return _fill(pattern, codes, {} if device_code is None else {"device": device_code})


def _fill(pattern: str, codes: Codes, values: dict[str, str]) -> str:
    known = {"prefix": codes.prefix, "company": codes.company, **values}
    if codes.branch is not None:
        known["branch"] = codes.branch
    known = {name: _printed(value) for name, value in known.items()}
    return _TOKEN_RE.sub(lambda m: known.get(m[1], m[0]), pattern)


def _printed(code: str) -> str:
    """کد شرکت و شعبه متن آزاد است و شمارهٔ صادرشده دیگر عوض نمی‌شود.

    آکولاد نباید توکن تازه بسازد، نویسهٔ پنهان یا جهت‌گردان نباید به شماره برسد و رقم همیشه لاتین است.
    """
    seen = (c for c in code if c.isprintable() and c not in "{}")
    return "".join(str(unicodedata.digit(c)) if c.isdigit() else c for c in seen)


def period_key(reset: ResetPolicy, doc_date: date, fiscal_year_id: UUID | None = None) -> str:
    """کلید شمارندهٔ این تاریخ. سال مالی را فراخوان می‌یابد؛ برای سیاست‌های دیگر لازم نیست."""
    match reset:
        case ResetPolicy.NEVER:
            return "all"
        case ResetPolicy.JALALI_YEAR:
            return period_keys(doc_date).year
        case ResetPolicy.JALALI_MONTH:
            return period_keys(doc_date).month
        case ResetPolicy.FISCAL_YEAR:
            if fiscal_year_id is None:
                raise ValueError("a fiscal_year series needs the fiscal year of the date")
            return f"fy:{fiscal_year_id}"


def period_matches(reset: ResetPolicy, key: str) -> bool:
    """آیا کلید دوره با سیاست بازنشانی می‌خواند؟ همتای `core.number_period_matches`."""
    pattern = {
        ResetPolicy.FISCAL_YEAR: _FY_KEY_RE,
        ResetPolicy.JALALI_YEAR: _JY_KEY_RE,
        ResetPolicy.JALALI_MONTH: _JM_KEY_RE,
    }
    return key == "all" if reset is ResetPolicy.NEVER else pattern[reset].fullmatch(key) is not None


def render_template(pattern: str, codes: Codes, doc_date: date, fiscal_year_label: str | None = None) -> str:
    """همهٔ توکن‌ها جز `{seq}`. `{jy}` و `{jm}` سال و ماه جلالی تاریخ سند است و `{fy}` کد سال مالی آن."""
    jy, jm, _ = to_jalali(doc_date)
    values = {"jy": f"{jy:04d}", "jy2": f"{jy % 100:02d}", "jm": f"{jm:02d}", "gy": f"{doc_date.year:04d}"}
    if fiscal_year_label is not None:
        values["fy"] = fiscal_year_label
    template = _fill(pattern, codes, values)
    if missing := tokens_of(template):
        raise ValueError(f"no value for {sorted(missing)}")
    return template


def render_number(template: str, value: int) -> str:
    """همتای `core.number_render`: صفر پیش از عدد تا طول خواسته؛ عدد بلندتر هرگز بریده نمی‌شود."""
    found = _SEQ_RE.findall(template)
    if len(found) != 1 or re.search(r"[{}]", _SEQ_RE.sub("", template)):
        raise ValueError("a template has exactly one {seq} token and no other token")
    text = str(value).rjust(int(found[0] or 0), "0")
    return _SEQ_RE.sub(text, template)


def issued_text_regex(pattern: str, codes: Codes) -> str:
    """عبارت باقاعدهٔ PostgreSQL برای هر متنی که این الگو می‌تواند بسازد؛ گروه نخست رقم‌های `{seq}` است.

    توکن تاریخ فقط به شکلش سنجیده می‌شود، پس گاهی متنی بیش از توان الگو را هم می‌پذیرد، ولی هرگز چیزی را جا نمی‌اندازد.
    برچسب سال مالی کوتاه‌ترین جور را می‌گیرد تا اگر به `{seq}` چسبیده است بزرگ‌ترین عدد ممکن به دست آید.
    """
    shapes = {"fy": r"[0-9A-Za-z._-]{1,20}?", "jy": "[0-9]{4}", "jy2": "[0-9]{2}", "jm": "[0-9]{2}", "gy": "[0-9]{4}"}
    expected = ""
    for part in _PART_RE.split(pattern):
        token = _TOKEN_RE.fullmatch(part)
        if _SEQ_RE.fullmatch(part):
            expected += "([0-9]+)"
        elif token is not None and token[1] in shapes:
            expected += shapes[token[1]]
        else:
            expected += re.escape(_fill(part, codes, {}))
    return f"^{expected}$"


def formatted_matches(pattern: str, codes: Codes, key: str, value: int, formatted: str) -> bool:
    """آیا متنی که دستگاه چاپ کرده همان شماره‌ای است که ثبت می‌شود؟

    این متن شمارهٔ قانونی فاکتور است؛ دستگاه خراب یا دست‌کاری‌شده نباید «K1-1405-7» چاپ کند و ۸ ثبت شود. توکن تاریخی که از
    کلید دوره پیدا نیست فقط رقم بودنش سنجیده می‌شود، چون تاریخ سند این‌جا نیست.
    """
    known: dict[str, str] = {
        "fy": r"\S{1,20}",
        "jy": "[0-9]{4}",
        "jy2": "[0-9]{2}",
        "jm": "(?:0[1-9]|1[0-2])",
        "gy": "[0-9]{4}",
    }
    if (year := _JY_KEY_RE.fullmatch(key)) or (year := _JM_KEY_RE.fullmatch(key)):
        known |= {"jy": year[1], "jy2": year[1][2:]}
        if year.re is _JM_KEY_RE:
            known["jm"] = year[2]
    expected = ""
    for part in _PART_RE.split(pattern):
        seq, token = _SEQ_RE.fullmatch(part), _TOKEN_RE.fullmatch(part)
        if seq is not None:
            expected += str(value).rjust(int(seq[1] or 0), "0")
        elif token is not None and token[1] in known:
            expected += known[token[1]]
        else:
            expected += re.escape(_fill(part, codes, {}))
    return re.fullmatch(expected, formatted) is not None
