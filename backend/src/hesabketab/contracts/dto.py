"""پایهٔ DTO (برنامهٔ فاز ۱ §۱.۶): تغییرناپذیر، فیلد ناشناخته رد می‌شود، و بدنهٔ خصمانه پیش از سنجش فیلدبه‌فیلد می‌ایستد.

هر خطای pydantic یک شیء پایتون است؛ بدنهٔ ۲ مگابایتی با صدها هزار مقدار نادرست، بی این سقف‌ها حلقهٔ رویداد را چند ثانیه نگه
می‌دارد. پس:

- شیئی با بیش از `MAX_UNKNOWN_FIELDS` کلید اضافه یک خطا می‌گیرد، نه یک خطا برای هر کلید؛
- هر فیلد مجموعه‌ای (`list`، `set`، `dict`) در ورودی `Field(max_length=…)` دارد و سقف پیش از سنجش عضوها بررسی می‌شود
  (`tests/unit/arch/test_dto_bounds.py` نبودش را در بدنهٔ هر مسیر رد می‌کند)؛
- متنی که PostgreSQL نمی‌پذیرد (U+0000، جانشین تنها) خطای همان فیلد است، نه ۵۰۰.

عدد، بولی و زمان در بدنهٔ درخواست نوع دقیق دارند: `StrictInt` و `StrictBool` از pydantic و `IsoDate` و `IsoTimestamp` از
همین فایل. pydantic بی این، `true` و `"1"` را عدد ۱، `"no"` را false و `0` را تاریخ ۱۹۷۰ می‌گرفت و سند در دورهٔ نادرست
شماره می‌گرفت. `tests/unit/arch/test_dto_types.py` بدنهٔ همهٔ مسیرها را می‌سنجد.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Mapping
from datetime import date, datetime
from typing import Annotated, Any, ClassVar, override

from annotated_types import MaxLen
from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, ValidationError, model_validator
from pydantic_core import InitErrorDetails, PydanticCustomError

from hesabketab.contracts.storable import unstorable_paths

__all__ = ["MAX_UNKNOWN_FIELDS", "Dto", "IsoDate", "IsoTimestamp"]

MAX_UNKNOWN_FIELDS = 20
_MAX_TEXT_ERRORS = 20
_COLLECTION = (Mapping, list, tuple, set, frozenset)
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def _iso_date(value: object) -> object:
    if isinstance(value, str) and _ISO_DATE.fullmatch(value) is None:
        raise ValueError("a date is YYYY-MM-DD")
    if not isinstance(value, str | date) or isinstance(value, datetime):
        raise ValueError("a date is text")
    return value


def _iso_timestamp(value: object) -> object:
    """عدد یا متن عددی یعنی ثانیهٔ یونیکس، که قرارداد ندارد."""
    if isinstance(value, str) and _ISO_DATE.match(value) is None:
        raise ValueError("a time is YYYY-MM-DDThh:mm:ssZ")
    if not isinstance(value, str | datetime):
        raise ValueError("a time is text")
    return value


IsoDate = Annotated[date, BeforeValidator(_iso_date)]
IsoTimestamp = Annotated[AwareDatetime, BeforeValidator(_iso_timestamp)]


class Dto(BaseModel):
    # hide_input_in_errors: متن ValidationError به لاگ و traceback می‌رسد و ورودی نادرست ممکن است رمز یا شمارهٔ ملی باشد
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    _size_limits: ClassVar[Mapping[str, int]] = {}  # نام فیلد (یا alias) ← max_length

    @classmethod
    @override
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        limits: dict[str, int] = {}
        for name, info in cls.model_fields.items():
            for bound in info.metadata:
                if isinstance(bound, MaxLen):
                    limits |= dict.fromkeys({name, info.alias or name}, bound.max_length)
        cls._size_limits = limits

    @model_validator(mode="before")
    @classmethod
    def _refuse_hostile_input(cls, data: Any) -> Any:
        if not isinstance(data, Mapping):
            return data
        errors: list[InitErrorDetails] = []
        if len(data) > len(cls.model_fields) + MAX_UNKNOWN_FIELDS:
            errors.append({"type": PydanticCustomError("extra_forbidden", "Too many unknown fields"), "input": None})
        for name, limit in cls._size_limits.items():
            value = data.get(name)
            if isinstance(value, _COLLECTION) and len(value) > limit:
                too_long = PydanticCustomError("too_long", "At most {max_length} items", {"max_length": limit})
                errors.append({"type": too_long, "loc": (name,), "input": None})
        if not errors:  # بدنه‌ای که از سقف گذشته پیمایش هم نمی‌شود
            bad_text = PydanticCustomError("unstorable_text", "Text contains a character that cannot be stored")
            errors += [
                {"type": bad_text, "loc": path, "input": None}
                for path in itertools.islice(unstorable_paths(data), _MAX_TEXT_ERRORS)
            ]
        if errors:
            raise ValidationError.from_exception_data(cls.__name__, errors, hide_input=True)
        return data
