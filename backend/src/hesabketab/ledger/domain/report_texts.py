"""نوشته‌های فایل اکسل گزارش‌ها به فارسی و انگلیسی. متن یادداشت‌ها در `report_notices.py` است."""

from __future__ import annotations

from datetime import date, datetime
from typing import Final
from zoneinfo import ZoneInfo

from hesabketab.kernel.time.clock import TEHRAN, to_utc
from hesabketab.kernel.time.jalali import to_jalali

__all__ = ["sheet_day", "sheet_moment", "text_of"]

_TEXTS: Final[dict[str, tuple[str, str]]] = {
    # نام گزارش‌ها
    "trial-balance": ("تراز آزمایشی", "Trial balance"),
    "account-ledger": ("کارت حساب", "Account ledger"),
    "journal-book": ("دفتر روزنامه", "Journal book"),
    "journal-book.operational": ("دفتر روزنامهٔ عملیاتی", "Operational journal"),
    "general-ledger-book": ("دفتر کل", "General ledger book"),
    "statement": ("صورت مالی", "Financial statement"),
    "abnormal-balances": ("ماندهٔ خلاف ماهیت", "Balances on the wrong side"),
    "control-reconciliation": ("تطبیق حساب‌های کنترلی", "Control account reconciliation"),
    # سر برگه
    "company": ("شرکت", "Company"),
    "fiscal_year": ("سال مالی", "Fiscal year"),
    "range": ("بازه", "Range"),
    "from_to": ("از {since} تا {to}", "{since} to {to}"),
    "as_of": ("زمان گزارش (تهران)", "Data as of (Tehran)"),
    "unit": ("واحد مبلغ", "Currency"),
    "accounts": ("حساب", "Account"),
    "details": ("تفصیلی", "Detail"),
    "branches": ("شعبه", "Branch"),
    "currency_filter": ("ارز سطرها", "Line currency"),
    "template": ("قالب", "Layout"),
    "error": ("خطا", "Error"),
    "warning": ("هشدار", "Warning"),
    "info": ("توضیح", "Note"),
    # ستون‌ها
    "code": ("کد حساب", "Account code"),
    "name": ("نام حساب", "Account name"),
    "detail_code": ("کد تفصیلی", "Detail code"),
    "detail_name": ("نام تفصیلی", "Detail name"),
    "branch_code": ("کد شعبه", "Branch code"),
    "branch_name": ("نام شعبه", "Branch name"),
    "currency": ("ارز", "Currency"),
    "rate": ("نرخ ارز", "Exchange rate"),
    "opening_debit": ("ماندهٔ ابتدا بدهکار", "Opening debit"),
    "opening_credit": ("ماندهٔ ابتدا بستانکار", "Opening credit"),
    "turnover_debit": ("گردش بدهکار", "Turnover debit"),
    "turnover_credit": ("گردش بستانکار", "Turnover credit"),
    "cumulative_debit": ("گردش از آغاز سال بدهکار", "Year to date debit"),
    "cumulative_credit": ("گردش از آغاز سال بستانکار", "Year to date credit"),
    "closing_debit": ("ماندهٔ پایان بدهکار", "Closing debit"),
    "closing_credit": ("ماندهٔ پایان بستانکار", "Closing credit"),
    "currency_debit": ("مانده به ارز بدهکار", "Closing debit in currency"),
    "currency_credit": ("مانده به ارز بستانکار", "Closing credit in currency"),
    "date": ("تاریخ", "Date"),
    "reference_no": ("شمارهٔ سند", "Voucher no."),
    "permanent_no": ("شمارهٔ دائم", "Permanent no."),
    "description": ("شرح", "Description"),
    "line_currency_debit": ("بدهکار به ارز", "Debit in currency"),
    "line_currency_credit": ("بستانکار به ارز", "Credit in currency"),
    "debit": ("بدهکار", "Debit"),
    "credit": ("بستانکار", "Credit"),
    "balance": ("مانده", "Balance"),
    "side": ("تشخیص", "Side"),
    "row": ("ردیف", "Row"),
    "title": ("شرح", "Title"),
    "this_year": ("این دوره", "This period"),
    "previous_year": ("سال پیش", "Previous year"),
    "nature": ("ماهیت حساب", "Expected side"),
    "state": ("نتیجه", "Result"),
    "ledger": ("مانده در دفتر کل", "Balance in the ledger"),
    "subledger": ("مانده در ریز حساب", "Balance in the details"),
    "ledger_in_currency": ("دفتر کل به ارز", "Ledger in currency"),
    "subledger_in_currency": ("ریز حساب به ارز", "Details in currency"),
    # مقدارها
    "total": ("جمع", "Total"),
    "memo_total": ("جمع حساب‌های انتظامی", "Total of memo accounts"),
    "opening_balance": ("ماندهٔ ابتدای بازه", "Balance at the start"),
    "range_total": ("گردش بازه", "Turnover of the range"),
    "closing_balance": ("ماندهٔ پایان بازه", "Balance at the end"),
    "side.debit": ("بد", "Dr"),
    "side.credit": ("بس", "Cr"),
    "state.ok": ("برابر", "Equal"),
    "state.difference": ("اختلاف", "Different"),
    "state.not_compared": ("مقایسه نشد", "Not compared"),
    "unplaced.unmapped": ("حساب بی‌ردیف", "Account without a row"),
    "unplaced.multi_mapped": ("حساب در چند ردیف", "Account in several rows"),
}


def text_of(name: str, locale: str) -> str:
    fa, en = _TEXTS[name]
    return en if locale.startswith("en") else fa


def sheet_day(day: date) -> str:
    """تاریخ شمسی با رقم لاتین، `1405/01/31`: در اکسل درست مرتب و صافی می‌شود."""
    return to_jalali(day).isoformat().replace("-", "/")


def sheet_moment(at: datetime) -> str:
    local = to_utc(at).astimezone(ZoneInfo(TEHRAN))
    return f"{sheet_day(local.date())} {local:%H:%M:%S}"
