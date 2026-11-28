"""فرادادهٔ اجباری هر revision (۰۱ §۵-۱۴-۱؛ بررسی با `hk migrations lint` در فاز ۱)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

__all__ = ["MigrationMeta"]


@dataclass(frozen=True, slots=True)
class MigrationMeta:
    module: str
    phase: Literal["expand", "data", "contract"]
    online_safe: bool
    transactional: bool = True
    requires_backfill: tuple[str, ...] = ()
    contract_floor: str | None = None  # فقط برای phase=contract: کمینهٔ نسخهٔ On-prem پشتیبانی‌شده (YYYY.M.P)

    def __post_init__(self) -> None:
        if (self.phase == "contract") != (self.contract_floor is not None):
            raise ValueError("contract_floor is required for, and only for, contract migrations")
