"""مبلغ همراه ارز. دقت مبلغ را ارز تعیین می‌کند: ریال اعشار ندارد."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Self

from pydantic import TypeAdapter, ValidationError

from hesabketab.kernel.http.errors import ErrorCode, FieldError, ProblemError
from hesabketab.kernel.money.amount import Amount, round_amount

__all__ = ["CurrencyRef", "Money"]

_AMOUNT: TypeAdapter[Decimal] = TypeAdapter(Amount)


@dataclass(frozen=True, slots=True)
class CurrencyRef:
    """ردیف `ref.currency` به اندازهٔ نیاز محاسبه."""

    code: str
    minor_unit: int


@dataclass(frozen=True, slots=True)
class Money:
    amount: Decimal
    currency: str

    @classmethod
    def parse(cls, value: str | Decimal, currency: CurrencyRef, *, pointer: str = "/amount") -> Self:
        """رشتهٔ قرارداد API به مبلغ. مبلغ نادرست یا پردقت‌تر از ارز ← ۴۲۲ با `pointer` همان فیلد؛ هرگز بی‌صدا گرد
        نمی‌شود.
        """
        try:
            amount = _AMOUNT.validate_python(value)
        except ValidationError:
            raise _invalid(pointer, ErrorCode.VALIDATION_AMOUNT_FORMAT) from None
        if amount != round_amount(amount, currency.minor_unit):
            raise _invalid(pointer, ErrorCode.VALIDATION_AMOUNT_PRECISION)
        return cls(amount, currency.code)


def _invalid(pointer: str, code: ErrorCode) -> ProblemError:
    return ProblemError(ErrorCode.VALIDATION_FAILED, errors=[FieldError(pointer=pointer, code=code)])
