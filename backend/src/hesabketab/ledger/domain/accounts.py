"""قاعده‌های خالص درخت حساب (۰۳ §۳؛ INV-LED-14، INV-LED-16). نه پایگاه داده می‌شناسد و نه درخواست."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "MAX_LEVEL",
    "NON_MONETARY_TAGS",
    "STATEMENT_PREFIXES",
    "AccountKind",
    "AccountType",
    "BranchRule",
    "CodeMode",
    "CurrencyPolicy",
    "Level",
    "Nature",
    "PostingPolicy",
    "Requirement",
    "StatementRow",
    "code_problem",
    "natural_side",
    "recoded",
    "slot_conflicts",
    "statement_rows_for",
    "statement_tags",
]

AccountKind = Literal["group", "posting"]
AccountType = Literal["asset", "liability", "equity", "income", "expense", "memo"]
Nature = Literal["debit", "credit", "none"]
PostingPolicy = Literal["open", "subledger_only", "system_only"]
CurrencyPolicy = Literal["base_only", "any", "fixed"]
BranchRule = Literal["required", "optional", "forbidden"]
Requirement = Literal["required", "optional", "forbidden"]
CodeMode = Literal["hierarchical", "free"]

MAX_LEVEL: Final = 9
_NATURAL: Final[Mapping[AccountType, Nature]] = {
    "asset": "debit",
    "expense": "debit",
    "liability": "credit",
    "equity": "credit",
    "income": "credit",
    "memo": "none",
}


# سرفصل صورت‌های مالی هر نوع حساب (۰۳ §۵-۱۰). برچسب‌های دیگر معنایی در صورت وضعیت و سود و زیان ندارند.
STATEMENT_PREFIXES: Final[Mapping[AccountType, tuple[str, ...]]] = {
    "asset": ("bs.nca.", "bs.ca."),
    "liability": ("bs.ncl.", "bs.cl."),
    "equity": ("bs.eq.",),
    "income": ("pl.",),
    "expense": ("pl.",),
    "memo": (),
}
# اقلام غیرپولی به نرخ روز تاریخی می‌مانند و تسعیر نمی‌شوند (استاندارد حسابداری ۱۶)
NON_MONETARY_TAGS: Final = frozenset(
    {"bs.nca.ppe_cost", "bs.nca.ppe_accdep", "bs.nca.intangible", "bs.ca.prepayments", "bs.ca.inventory",
     "bs.cl.advances"}
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class StatementRow:
    """یک سرفصل صورت وضعیت مالی یا سود و زیان که حساب‌ها در آن جمع می‌شوند."""

    template: str
    version: int
    code: str
    label: str
    tags: tuple[str, ...]


def statement_tags(tags: Iterable[str]) -> list[str]:
    """برچسب‌هایی که جای حساب را در صورت وضعیت مالی یا سود و زیان می‌گویند."""
    return sorted({tag for tag in tags if tag.startswith(("bs.", "pl."))})


def statement_rows_for(account_type: AccountType, rows: Iterable[StatementRow]) -> list[StatementRow]:
    """سرفصل‌هایی که حساب این نوع در آن‌ها درست می‌نشیند؛ دارایی در بدهی‌ها، صورت را نامتوازن می‌کند."""
    prefixes = STATEMENT_PREFIXES[account_type]
    return [row for row in rows if prefixes and any(tag.startswith(prefixes) for tag in row.tags)]


@dataclass(frozen=True, slots=True)
class Level:
    """یک سطح کدینگ. طول خالی یعنی کد این سطح و سطح‌های پس از آن طول ثابت ندارد."""

    level_no: int
    segment_length: int | None


def natural_side(account_type: AccountType) -> Nature:
    """ماهیت پیش‌فرض: دارایی و هزینه بدهکار، بدهی، حقوق مالکانه و درآمد بستانکار، انتظامی بی ماهیت.

    حساب کاهنده (استهلاک انباشته، برگشت از فروش) ماهیت وارونه دارد و کاربر آن را خودش می‌گوید.
    """
    return _NATURAL[account_type]


def recoded(code: str, old_root: str, new_root: str) -> str:
    """کد یک حساب زیر `old_root` پس از آن‌که ریشه `new_root` شد: فقط پیشوند عوض می‌شود."""
    if not code.startswith(old_root):
        raise ValueError(f"{code!r} is not below {old_root!r}")
    return new_root + code[len(old_root) :]


def code_problem(code: str, level: int, parent_code: str | None, mode: CodeMode, levels: Sequence[Level]) -> bool:
    """آیا این کد در این جای درخت نادرست است؟ همان قاعدهٔ `ledger.account_guard`، پیش از رفتن به پایگاه داده."""
    if levels and level not in {item.level_no for item in levels}:
        return True
    if mode == "free":
        return False
    if not (code.isascii() and code.isdigit()):
        return True
    if parent_code is not None and not (code.startswith(parent_code) and len(code) > len(parent_code)):
        return True
    lengths = [item.segment_length for item in levels if item.level_no <= level]
    known = [length for length in lengths if length is not None]
    return bool(levels) and len(known) == len(lengths) and len(code) != sum(known)


def slot_conflicts(rules: Iterable[tuple[str, int, Requirement]]) -> Collection[str]:
    """کد بُعدهایی که با هم نمی‌سازند: در هر جایگاه یک نوع اجباری است، و کنار آن هیچ نوع دیگری مجاز نیست."""
    slots: dict[int, list[tuple[str, Requirement]]] = {}
    for code, slot, requirement in rules:
        if requirement != "forbidden":
            slots.setdefault(slot, []).append((code, requirement))
    return {
        code
        for allowed in slots.values()
        if len(allowed) > 1 and any(requirement == "required" for _, requirement in allowed)
        for code, _ in allowed
    }
