"""متن موانع قطعی‌کردن، بستن سال، تسعیر و افتتاحیه، با همزاد انگلیسی و جایی که کاربر باید برود.

کد مانع و نشانی صفحه قرارداد API است. موانع ماژول‌های دیگر از `period_close_hook` و `year_end_hook` با کد خودشان می‌آید و متنی
ندارد؛ برای آن‌ها یک متن عمومی هست که کاربر را به همان ماژول می‌فرستد.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Final, Literal, NamedTuple
from uuid import UUID

from hesabketab.contracts.dto import Dto
from hesabketab.kernel.text import group_digits, to_persian_digits
from hesabketab.kernel.time.jalali import to_jalali

__all__ = [
    "OBSTACLES",
    "OTHER_MODULE",
    "LocalText",
    "ObstacleText",
    "Severity",
    "count_fa",
    "day_fa",
    "fiscal_year_link",
    "fx_link",
    "journal_link",
    "journals_link",
    "mapping_link",
    "opening_link",
    "recurring_link",
]

type Severity = Literal["blocker", "warning"]


class LocalText(Dto):
    """یک متن آمادهٔ نمایش به هر دو زبان."""

    fa: str
    en: str


class ObstacleText(NamedTuple):
    title: LocalText
    hint: LocalText


def _text(title_fa: str, title_en: str, hint_fa: str, hint_en: str) -> ObstacleText:
    return ObstacleText(LocalText(fa=title_fa, en=title_en), LocalText(fa=hint_fa, en=hint_en))


OTHER_MODULE: Final = _text(
    "کار ناتمام در بخش دیگری از برنامه",
    "Unfinished work in another module",
    "این کار را در همان بخش تمام کنید و دوباره بررسی کنید.",
    "Finish this work in that module, then check again.",
)

OBSTACLES: Final[Mapping[str, ObstacleText]] = {
    # ---------------------------------------------------------------- قطعی‌کردن
    "ledger.future_date": _text(
        "تاریخ آینده قطعی نمی‌شود",
        "A future date cannot be finalized",
        "حداکثر تا امروز قطعی کنید. پس از قطعی شدن، هیچ سندی در آن روزها ثبت نمی‌شود.",
        "Finalize up to today at most. No voucher can be posted on a finalized day.",
    ),
    "ledger.opening_pending": _text(
        "سند افتتاحیهٔ سال کامل نشده است",
        "The opening of the year is not complete",
        "در سال اول، ماندهٔ اول دوره را وارد و افتتاحیه را کامل کنید. در سال‌های بعد، سال قبل را ببندید.",
        "In the first year, enter the opening balances and complete the opening. Later, close the previous year.",
    ),
    "ledger.opening_unbalanced": _text(
        "افتتاحیه تراز نیست",
        "The opening does not balance",
        "ماندهٔ حساب تراز افتتاحیه باید صفر شود. حساب جامانده را پیدا و وارد کنید.",
        "The balance of the opening clearing account must be zero. Find and enter the missing account.",
    ),
    "ledger.year_not_closed": _text(
        "سال هنوز بسته نشده است",
        "The year is not closed yet",
        "روز آخر سال پیش از بستن سال قطعی نمی‌شود، چون سندهای بستن سال در همان روز ثبت می‌شوند. اول سال را ببندید.",
        "The last day cannot be finalized before the year is closed, because the closing vouchers use that day.",
    ),
    "ledger.not_reviewed": _text(
        "سند بررسی‌نشده",
        "Vouchers that are not reviewed",
        "تنظیم شرکت می‌گوید هر سند پیش از قطعی شدن بررسی شود. این سندها را بررسی کنید.",
        "The company asks for a review of every voucher before finalization. Review these vouchers.",
    ),
    "ledger.fx_reversal_pending": _text(
        "برگشت تسعیر هنوز ثبت نشده است",
        "A revaluation has not been reversed yet",
        "برگشت تسعیر هر شب خودکار ثبت می‌شود و دورهٔ آن روز باید باز باشد. تسعیر را دوباره اجرا کنید یا دوره را باز کنید.",
        "It is reversed automatically every night and needs an open period. Run the revaluation again or open the period.",
    ),
    "ledger.draft_pending": _text(
        "پیش‌نویس ارسال‌نشده",
        "Drafts that are not posted",
        "پیش‌نویس‌ها را ثبت یا حذف کنید. پس از این کار دیگر در این تاریخ‌ها ثبت نمی‌شوند.",
        "Post or delete the drafts. Afterwards they cannot be posted on these dates.",
    ),
    "ledger.approval_pending": _text(
        "سند منتظر تأیید",
        "Vouchers waiting for approval",
        "از تأییدکننده بخواهید تأیید یا رد کند، سپس سند را ثبت کنید.",
        "Ask the approver to decide, then post the voucher.",
    ),
    "ledger.recurring_due": _text(
        "سند تکرارشونده‌ای که موعدش رسیده است",
        "Recurring vouchers that are due",
        "سندهای این بازه هنوز ساخته نشده‌اند. از صفحهٔ سندهای تکرارشونده آن‌ها را بسازید یا الگو را متوقف کنید.",
        "The vouchers of this range are not made yet. Make them from the recurring page, or pause the pattern.",
    ),
    "ledger.previous_year_reopen": _text(
        "سال قبل دیگر باز نمی‌شود",
        "The previous year can no longer be reopened",
        "با قطعی شدن افتتاحیهٔ این سال، سال قبل بازگشایی نمی‌شود. اصلاح سال قبل با سند تعدیلات سنواتی در همین سال است.",
        "Once this opening is permanent the previous year stays closed. Correct it with a prior-period adjustment here.",
    ),
    # ---------------------------------------------------------------- بستن سال
    "ledger.period_open": _text(
        "دورهٔ باز",
        "Open periods",
        "همهٔ دوره‌های سال را ببندید.",
        "Close every period of the year.",
    ),
    "ledger.year_not_ended": _text(
        "سال مالی هنوز تمام نشده است",
        "The fiscal year has not ended yet",
        "پس از بستن سال، سندی در روزهای مانده ثبت نمی‌شود، مگر سال را باز کنید.",
        "After the close nothing can be posted on the remaining days unless you reopen the year.",
    ),
    "ledger.fx_revaluation_missing": _text(
        "ماندهٔ ارزی تسعیر نشده است",
        "Foreign balances are not revalued",
        "تسعیر دورهٔ آخر سال را اجرا کنید.",
        "Run the revaluation of the last period of the year.",
    ),
    "ledger.fx_rate_missing": _text(
        "نرخ ارز پایان سال نیست",
        "No exchange rate at the end of the year",
        "نرخ این ارز را برای پایان سال وارد کنید و دوباره تسعیر کنید.",
        "Enter the rate of this currency for the end of the year, then revalue again.",
    ),
    "ledger.mapping_incomplete": _text(
        "حساب بستن سال معین نیست",
        "An account of the year end is not chosen",
        "برای این کلید نگاشت حساب درست را انتخاب کنید.",
        "Choose the right account for this mapping key.",
    ),
    "ledger.control_difference": _text(
        "حساب کنترل با دفتر ماژولش نمی‌خواند",
        "A control account does not match its subledger",
        "ماندهٔ این حساب در دفتر کل با جمع ریز آن فرق دارد. اختلاف را در همان ماژول پیدا کنید.",
        "The ledger balance differs from the total of its details. Find the difference in that module.",
    ),
    "ledger.control_unchecked": _text(
        "حساب کنترلی که سنجیده نمی‌شود",
        "A control account that cannot be checked",
        "ماژول صاحب این حساب روشن است ولی ریز آن را نمی‌دهد. به پشتیبانی خبر بدهید.",
        "The module that owns this account is on but gives no details. Tell support.",
    ),
    "ledger.clearing_balance": _text(
        "حساب معلق یا تراز افتتاحیه صفر نیست",
        "A suspense or opening clearing account is not zero",
        "این حساب جای موقت است و نباید به سال بعد برود. ماندهٔ آن را به حساب درستش ببرید.",
        "This account is a temporary place and must not go to the next year. Move its balance to the right account.",
    ),
    "ledger.transit_balance": _text(
        "حساب واسط مانده دارد",
        "A transit account has a balance",
        "اگر پول یا کالا هنوز در راه است، همین مانده به سال بعد می‌رود. وگرنه پیش از بستن سال آن را روشن کنید.",
        "If the money or goods are still on the way the balance goes to the next year. Otherwise clear it first.",
    ),
    "ledger.inactive_account_balance": _text(
        "حساب غیرفعال مانده دارد",
        "An inactive account has a balance",
        "مانده به سال بعد می‌رود، ولی سند تازه در این حساب ثبت نمی‌شود. اگر لازم است حساب را فعال کنید.",
        "The balance goes to the next year, but nothing new can be posted there. Activate the account if needed.",
    ),
    "ledger.no_activity": _text(
        "هیچ مانده‌ای برای انتقال نیست",
        "There is no balance to carry over",
        "بستن سال، ماندهٔ حساب‌ها را به سال بعد می‌برد. دست‌کم سرمایه و دارایی شرکت را ثبت کنید.",
        "The close carries the balances to the next year. Record at least the capital and assets of the company.",
    ),
    "ledger.redenomination_factor_missing": _text(
        "ضریب حذف صفر پول ملی معین نیست",
        "The redenomination factor is not published",
        "ارز سال بعد فرق دارد و ضریب رسمی آن هنوز در برنامه نیست. بستهٔ قواعد تازه را نصب کنید.",
        "The next year uses another currency and its official factor is not installed. Install the new rules package.",
    ),
    "ledger.next_year_not_ready": _text(
        "سال بعد افتتاحیه نمی‌پذیرد",
        "The next year cannot take an opening",
        "سال بعد باید باز و بی افتتاحیه باشد و دورهٔ اول آن قفل نباشد.",
        "The next year must be open, without an opening, and its first period must not be locked.",
    ),
}


# ---------------------------------------------------------------- نشانی صفحه‌ها


def journal_link(journal_id: UUID) -> str:
    return f"/accounting/journals/{journal_id}"


def journals_link(fiscal_year_id: UUID, query: str) -> str:
    return f"/accounting/journals?fiscal_year_id={fiscal_year_id}&{query}"


def fiscal_year_link(fiscal_year_id: UUID) -> str:
    return f"/settings/accounting/fiscal-years?year={fiscal_year_id}"


def opening_link(fiscal_year_id: UUID) -> str:
    return f"/accounting/opening?fiscal_year_id={fiscal_year_id}"


def fx_link(period_id: UUID) -> str:
    return f"/accounting/fx-revaluation?period_id={period_id}"


def recurring_link() -> str:
    return "/accounting/recurring?status=active"


def mapping_link(posting_key: str) -> str:
    return f"/settings/accounting/mapping?key={posting_key}"


# ---------------------------------------------------------------- نوشتن تاریخ و شمار در متن


def day_fa(day: date) -> str:
    """تاریخ شمسی با رقم فارسی: «۱۴۰۵/۱۲/۲۹»."""
    year, month, number = to_jalali(day)
    return to_persian_digits(f"{year:04d}/{month:02d}/{number:02d}")


def count_fa(value: int) -> str:
    return to_persian_digits(group_digits(str(value))).replace(",", "٬")
