"""محاسبهٔ خالص گزارش‌ها: ستون‌های تراز، جمع شدن حساب‌ها در سطح بالاتر و بازهٔ سال پیش (۰۳ §۵-۱۱).

از هر حساب فقط چهار عدد می‌آید: گردش بدهکار و بستانکار ابتدا (OD، OC) و گردش بدهکار و بستانکار دوره (PD، PC). همهٔ
ستون‌های تراز ۲، ۴، ۶ و ۸ ستونی از همین چهار عدد ساخته می‌شوند، پس گردش و مانده هرگز از دو جای جدا نمی‌آیند.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Final, Self
from uuid import UUID

from hesabketab.kernel.time.jalali import from_jalali, month_length, to_jalali

__all__ = ["ZERO", "AccountNode", "Chart", "Sides", "Turnover", "a_year_earlier"]

ZERO: Final = Decimal(0)


@dataclass(frozen=True, slots=True)
class Sides:
    """یک جفت ستون بدهکار و بستانکار."""

    debit: Decimal = ZERO
    credit: Decimal = ZERO

    @classmethod
    def of_net(cls, net: Decimal) -> Self:
        """ماندهٔ خالص در طرف خودش؛ صفر در هیچ طرف نیست."""
        return cls(debit=net) if net > 0 else cls(credit=-net)

    @property
    def net(self) -> Decimal:
        return self.debit - self.credit

    def __add__(self, other: Sides) -> Sides:
        return Sides(self.debit + other.debit, self.credit + other.credit)

    def __bool__(self) -> bool:
        return self.debit != 0 or self.credit != 0


@dataclass(frozen=True, slots=True)
class Turnover:
    """گردش ابتدا و گردش دورهٔ یک حساب یا یک گروه."""

    before: Sides = field(default_factory=Sides)
    during: Sides = field(default_factory=Sides)

    def __add__(self, other: Turnover) -> Turnover:
        return Turnover(self.before + other.before, self.during + other.during)

    def __bool__(self) -> bool:
        return bool(self.before) or bool(self.during)

    @property
    def opening(self) -> Sides:
        return Sides.of_net(self.before.net)

    @property
    def cumulative(self) -> Sides:
        return self.before + self.during

    @property
    def closing(self) -> Sides:
        return Sides.of_net(self.cumulative.net)

    def against(self, nature: str) -> bool:
        """ماندهٔ پایان خلاف ماهیت حساب است؟ حساب بی ماهیت یا بی مانده هرگز."""
        net = self.cumulative.net
        return (nature == "debit" and net < 0) or (nature == "credit" and net > 0)


@dataclass(frozen=True, slots=True)
class AccountNode:
    id: UUID
    parent_id: UUID | None
    level: int
    code: str
    name: str
    kind: str
    account_type: str
    nature: str
    role: str | None

    @property
    def is_memo(self) -> bool:
        return self.account_type == "memo"


class Chart:
    """درخت امروز حساب‌ها. سند به حساب می‌چسبد نه به والدش؛ پس حسابی که وسط سال جابه‌جا شده با همهٔ گردشش زیر والد تازه
    دیده می‌شود."""

    def __init__(self, nodes: Iterable[AccountNode]) -> None:
        self.nodes: Mapping[UUID, AccountNode] = {node.id: node for node in nodes}

    def __getitem__(self, account_id: UUID) -> AccountNode:
        return self.nodes[account_id]

    def at_level(self, account_id: UUID, level: int | None) -> AccountNode:
        """نیای حساب در این سطح؛ حساب کم‌عمق‌تر (کدینگ بی درخت) خودش می‌ماند. `None`: خود حساب."""
        node = self.nodes[account_id]
        if level is None:
            return node
        while node.level > level and node.parent_id is not None:
            node = self.nodes[node.parent_id]
        return node

    def path(self, account_id: UUID) -> tuple[str, ...]:
        """کد نیاها تا خود حساب؛ ترتیب گزارش است، چه کدینگ درختی باشد و چه کدها آزاد باشند."""
        node, codes = self.nodes[account_id], []
        while True:
            codes.append(node.code)
            if node.parent_id is None:
                return tuple(reversed(codes))
            node = self.nodes[node.parent_id]

    def below(self, account_id: UUID) -> list[UUID]:
        """خود حساب و هرچه زیر آن است."""
        children: dict[UUID | None, list[UUID]] = {}
        for node in self.nodes.values():
            children.setdefault(node.parent_id, []).append(node.id)
        found, waiting = [], [account_id]
        while waiting:
            current = waiting.pop()
            found.append(current)
            waiting += children.get(current, ())
        return found

    def posting_below(self, account_id: UUID) -> list[UUID]:
        return [i for i in self.below(account_id) if self.nodes[i].kind == "posting"]


def a_year_earlier(day: date) -> date:
    """همین روز در سال شمسی پیش؛ ۳۰ اسفند سال کبیسه، ۲۹ اسفند سال پیش است."""
    on = to_jalali(day)
    year = on.year - 1
    return from_jalali(year, on.month, min(on.day, month_length(year, on.month)))
