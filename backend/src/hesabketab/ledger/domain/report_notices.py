"""یادداشت‌های گزارش: هر شرطی که معنی عددها را عوض می‌کند، با متن ساده و همزاد انگلیسی (برنامهٔ فاز ۱، S12).

کد یادداشت قرارداد API است و عوض نمی‌شود. متن را پاسخ گزارش و برگهٔ اکسل هر دو از همین‌جا می‌گیرند، پس فایل چاپ‌شده هم همان
هشدارهای صفحه را دارد.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Final, Literal, NamedTuple

from hesabketab.kernel.canonical import decimal_text
from hesabketab.kernel.text import group_digits, to_persian_digits
from hesabketab.kernel.time.jalali import to_jalali

__all__ = ["NOTICES", "NoticeCode", "Severity", "day_text", "notice_text"]

type Severity = Literal["info", "warning", "error"]
type NoticeCode = Literal[
    "temporary_included",
    "permanent_only",
    "permanent_through",
    "nothing_permanent",
    "closing_included",
    "closing_excluded",
    "voided_included",
    "scope_limited",
    "rehearsal_company",
    "opening_pending",
    "buckets_unverified",
    "buckets_broken",
    "buckets_broken_used",
    "rows_truncated",
    "unplaced_accounts",
    "shared_accounts",
    "check_failed",
    "template_unapproved",
    "no_previous_year",
    "previous_currency_differs",
    "hidden_vouchers",
    "module_inactive",
    "books_code_missing",
]


class _Notice(NamedTuple):
    severity: Severity
    fa: str
    en: str


NOTICES: Final[Mapping[NoticeCode, _Notice]] = {
    "temporary_included": _Notice(
        "info",
        "سندهای موقت هم در این گزارش حساب شده‌اند و ممکن است هنوز عوض شوند.",
        "Temporary vouchers are counted in this report and may still change.",
    ),
    "permanent_only": _Notice(
        "info", "فقط سندهای قطعی حساب شده‌اند.", "Only permanent vouchers are counted."
    ),
    "permanent_through": _Notice(
        "warning",
        "سندها فقط تا {day} قطعی شده‌اند. این گزارش هم تا همان روز است.",
        "Vouchers are permanent only through {day}, so this report ends on that day.",
    ),
    "nothing_permanent": _Notice(
        "warning",
        "هنوز هیچ سندی از این سال قطعی نشده است؛ برای همین این گزارش خالی است.",
        "No voucher of this year is permanent yet, so this report is empty.",
    ),
    "closing_included": _Notice(
        "info",
        "سندهای بستن سال هم حساب شده‌اند؛ پس حساب‌های بسته‌شده مانده ندارند.",
        "Year-closing vouchers are counted, so closed accounts have no balance.",
    ),
    "closing_excluded": _Notice(
        "info", "سندهای بستن سال حساب نشده‌اند.", "Year-closing vouchers are not counted."
    ),
    "voided_included": _Notice(
        "info",
        "سندهای باطل‌شده و قرینهٔ آن‌ها هم در گردش آمده‌اند. ماندهٔ حساب‌ها فرقی نمی‌کند.",
        "Voided vouchers and their mirrors are part of the turnover. Balances are the same.",
    ),
    "scope_limited": _Notice(
        "warning",
        "شما فقط بخشی از شعبه‌ها یا مرکزهای هزینه را می‌بینید. این عددها مال کل شرکت نیست و ممکن است تراز نباشد.",
        "You see only some branches or cost centres. These numbers are not for the whole company and may not balance.",
    ),
    "rehearsal_company": _Notice(
        "warning",
        "این شرکت آزمایشی است و عددهایش ارزش رسمی ندارد.",
        "This is a rehearsal company. Its numbers have no official value.",
    ),
    "opening_pending": _Notice(
        "warning",
        "سند افتتاحیهٔ این سال هنوز ثبت نشده است. اگر از پیش مانده‌ای بوده، در این عددها نیست.",
        "The opening voucher of this year is not posted yet. Balances from before this year are not in these numbers.",
    ),
    "buckets_unverified": _Notice(
        "info",
        "مانده‌های آماده هنوز با تک‌تک سندها سنجیده نشده‌اند. این کار هر شب خودکار انجام می‌شود.",
        "The stored balances have not been compared with the vouchers yet. This is done every night.",
    ),
    "buckets_broken": _Notice(
        "warning",
        "مانده‌های آماده با سندها نمی‌خواند؛ برای همین این گزارش از خود سندها حساب شد. به پشتیبانی خبر دهید.",
        "The stored balances do not match the vouchers, so this report was counted from the vouchers. Tell support.",
    ),
    "buckets_broken_used": _Notice(
        "error",
        "مانده‌های آماده با سندها نمی‌خواند و این گزارش از روی همان‌هاست. به عددها تکیه نکنید و به پشتیبانی خبر دهید.",
        "The stored balances do not match the vouchers and this report uses them. Do not rely on it and tell support.",
    ),
    "rows_truncated": _Notice(
        "warning",
        "از {rows} سطر فقط {shown} سطر اول آمده است. جمع‌ها مال همهٔ سطرهاست و همهٔ سطرها در فایل اکسل هست.",
        "Only the first {shown} of {rows} rows are here. The totals cover all rows, and the Excel file has them all.",
    ),
    "unplaced_accounts": _Notice(
        "warning",
        "{accounts} حساب مانده دارد ولی جایی در این صورت مالی ندارد. جای آن‌ها را در تنظیم صورت‌های مالی مشخص کنید.",
        "{accounts} accounts have a balance but no row in this statement. Choose their rows in the statement settings.",
    ),
    "shared_accounts": _Notice(
        "warning",
        "{accounts} حساب در بیش از یک سطر این صورت مالی شمرده شده است. جای درست آن‌ها را مشخص کنید.",
        "{accounts} accounts are counted in more than one row of this statement. Choose one row for them.",
    ),
    "check_failed": _Notice(
        "error",
        "«{row}» باید صفر باشد ولی {difference} است. تا این اختلاف پیدا نشود به این صورت مالی تکیه نکنید.",
        "\"{row}\" must be zero but is {difference}. Do not rely on this statement until the difference is found.",
    ),
    "template_unapproved": _Notice(
        "warning",
        "شکل این صورت مالی را هنوز حسابدار رسمی تأیید نکرده است.",
        "An official accountant has not approved the layout of this statement yet.",
    ),
    "no_previous_year": _Notice(
        "info",
        "سال مالی پیش در برنامه نیست؛ برای همین ستون سال پیش خالی است.",
        "The previous fiscal year is not in the program, so the column of the previous year is empty.",
    ),
    "previous_currency_differs": _Notice(
        "info",
        "ارز سال پیش {currency} است و با ارز امسال فرق دارد؛ برای همین ستون سال پیش خالی است.",
        "The previous year is kept in {currency}, not in the currency of this year, so its column is empty.",
    ),
    "hidden_vouchers": _Notice(
        "info",
        "بعضی سندها سطری در شعبه‌های دیگر دارند؛ مبلغشان این‌جا هست ولی خود سند برای شما باز نمی‌شود.",
        "Some vouchers have lines in other branches. Their amounts are here, but you cannot open those vouchers.",
    ),
    "module_inactive": _Notice(
        "info",
        "بخشی که ریز حساب «{account}» را نگه می‌دارد هنوز فعال نیست؛ پس این حساب مقایسه نشد.",
        "The part of the program that keeps the details of \"{account}\" is not active yet, so it was not compared.",
    ),
    "books_code_missing": _Notice(
        "warning",
        "کد رهگیری ثبت دفترهای این سال را هنوز وارد نکرده‌اید. پیش از ثبت ارسال، آن را در سال مالی بنویسید.",
        "This year's books have no registration code. Write it in the fiscal year before you mark the file sent.",
    ),
}  # fmt: skip


def day_text(day: date, locale: str) -> str:
    """روز به تقویم زبان خواننده: `۱۴۰۵/۰۹/۰۱` یا `2026-11-22`."""
    if locale.startswith("en"):
        return day.isoformat()
    return to_persian_digits(to_jalali(day).isoformat().replace("-", "/"))


def notice_text(code: NoticeCode, params: Mapping[str, object], locale: str) -> str:
    notice = NOTICES[code]
    english = locale.startswith("en")
    return (notice.en if english else notice.fa).format_map({k: _shown(v, locale) for k, v in params.items()})


def _shown(value: object, locale: str) -> str:
    if isinstance(value, date):
        return day_text(value, locale)
    if isinstance(value, int | Decimal):
        text = group_digits(decimal_text(Decimal(value)))
        return text if locale.startswith("en") else to_persian_digits(text)
    return str(value)
