"""قاعده‌های فیلد سفارشی بی پایگاه داده (۰۲ §۵.۱۰): سنجش تعریف و مقدار، و طرح JSON برای فرم.

سنجش مقدار همتای `core.custom_field_value_valid` است؛ پایگاه داده همان را دوباره می‌سنجد و این‌جا خطا نشانی فیلد دارد.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

from hesabketab.kernel.canonical import decimal_text
from hesabketab.kernel.text.normalize import fa_normalize_text

__all__ = [
    "MAX_OPTIONS",
    "CustomFieldDef",
    "DataType",
    "FieldOption",
    "definition_problems",
    "json_schema",
    "normalized_value",
    "value_is_valid",
]

MAX_OPTIONS = 500
_MAX_INT = 10**18
_DEFAULT_LENGTH = {"text": 200, "long_text": 4000}
_DECIMAL_RE = re.compile(r"-?[0-9]{1,18}(\.[0-9]{1,6})?")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_UUID_RE = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


class DataType(StrEnum):
    TEXT = "text"
    LONG_TEXT = "long_text"
    INT = "int"
    DECIMAL = "decimal"
    BOOL = "bool"
    DATE = "date"
    ENUM = "enum"
    MULTI_ENUM = "multi_enum"
    REF = "ref"


_TEXTUAL = frozenset({DataType.TEXT, DataType.LONG_TEXT})
_NUMERIC = frozenset({DataType.INT, DataType.DECIMAL})
_CHOICES = frozenset({DataType.ENUM, DataType.MULTI_ENUM})


@dataclass(frozen=True, slots=True)
class FieldOption:
    code: str
    label_fa: str
    label_en: str | None = None
    is_active: bool = True


@dataclass(frozen=True, slots=True)
class CustomFieldDef:
    """یک تعریف. `default_value` مقدار JSON است."""

    id: UUID
    entity_type: str
    code: str
    label_fa: str
    label_en: str | None
    data_type: DataType
    ref_entity: str | None
    options: tuple[FieldOption, ...]
    is_required: bool
    default_value: Any
    max_length: int | None
    min_value: Decimal | None
    max_value: Decimal | None
    is_indexed: bool
    read_permission: str | None
    write_permission: str | None
    position: int
    status: str

    @property
    def length_limit(self) -> int:
        return self.max_length or _DEFAULT_LENGTH.get(self.data_type, 0)


def normalized_value(field: CustomFieldDef, value: Any) -> Any:
    """مقدار ذخیره‌شدنی: متن نرمال، شناسه با حروف کوچک و عدد اعشاری بی صفر اضافه. متن خالی یعنی نبود مقدار.

    شکل یکتای عدد اعشاری پاسخ فیلتر برابری را با نمایه و بی نمایه یکی می‌کند. همتای SQL آن
    `core.custom_field_value_canonical` است.
    """
    if not isinstance(value, str):
        return value
    if field.data_type in _TEXTUAL:
        return fa_normalize_text(value) or None
    if field.data_type is DataType.REF and _UUID_RE.fullmatch(value):
        return value.lower()
    if field.data_type is DataType.DECIMAL and _DECIMAL_RE.fullmatch(value):
        return decimal_text(Decimal(value))
    return value


def value_is_valid(field: CustomFieldDef, value: Any) -> bool:  # noqa: PLR0911 — یک شاخه برای هر نوع
    """آیا مقدار با نوع و محدودهٔ فیلد می‌خواند؟ عدد اعشاری رشته است و `float` در هیچ نوعی پذیرفته نیست."""
    match field.data_type:
        case DataType.TEXT | DataType.LONG_TEXT:
            return isinstance(value, str) and len(value) <= field.length_limit
        case DataType.INT:
            whole = isinstance(value, int) and not isinstance(value, bool) and abs(value) < _MAX_INT
            return whole and _within(field, Decimal(value))
        case DataType.DECIMAL:
            written = isinstance(value, str) and _DECIMAL_RE.fullmatch(value) is not None
            return written and _within(field, Decimal(value))
        case DataType.BOOL:
            return isinstance(value, bool)
        case DataType.DATE:
            return isinstance(value, str) and _DATE_RE.fullmatch(value) is not None and _is_day(value)
        case DataType.ENUM:
            return isinstance(value, str) and value in {o.code for o in field.options}
        case DataType.MULTI_ENUM:
            codes = {o.code for o in field.options}
            return (
                isinstance(value, list)
                and all(isinstance(v, str) and v in codes for v in value)
                and len(set(value)) == len(value)
            )
        case DataType.REF:
            return isinstance(value, str) and _UUID_RE.fullmatch(value) is not None


def _within(field: CustomFieldDef, number: Decimal) -> bool:
    above = field.min_value is None or number >= field.min_value
    return above and (field.max_value is None or number <= field.max_value)


def _is_day(value: str) -> bool:
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def definition_problems(field: CustomFieldDef, entity_types: Iterable[str]) -> list[str]:
    """نام ستون‌هایی که با نوع فیلد نمی‌خوانند، یا هیچ. همان CHECKهای جدول است با چند قاعده بیشتر:

    مقدار پیش‌فرض خودش باید معتبر باشد، وگرنه تریگر آن را روی هر ردیف تازه می‌گذاشت؛ کد گزینه‌ها یکتاست؛ محدوده و طول فقط
    برای نوعی است که معنا دارد؛ `ref` فقط به منبعی که خودش فیلد سفارشی دارد.
    """
    kind = field.data_type
    codes = [o.code for o in field.options]
    checks = {
        "options": (kind in _CHOICES) == bool(codes) and len(set(codes)) == len(codes) <= MAX_OPTIONS,
        "ref_entity": (field.ref_entity in set(entity_types)) if kind is DataType.REF else field.ref_entity is None,
        "max_length": field.max_length is None or kind in _TEXTUAL,
        "min_value": field.min_value is None or kind in _NUMERIC,
        "max_value": (field.max_value is None or kind in _NUMERIC) and _range_has_a_value(field),
        "is_indexed": not field.is_indexed or kind is not DataType.LONG_TEXT,
        "default_value": not field.is_required
        if field.default_value is None
        else value_is_valid(field, field.default_value),
    }
    return [name for name, passed in checks.items() if not passed]


def _range_has_a_value(field: CustomFieldDef) -> bool:
    if field.min_value is None or field.max_value is None:
        return True
    if field.data_type is DataType.INT:  # بازهٔ ۱٫۵ تا ۱٫۷ هیچ عدد صحیحی ندارد
        return math.ceil(field.min_value) <= math.floor(field.max_value)
    return field.min_value <= field.max_value


def json_schema(entity_type: str, fields: Sequence[CustomFieldDef], read_only: frozenset[str]) -> dict[str, Any]:
    """طرح JSON (۲۰۲۰-۱۲) برای فرم پویا، به ترتیب نمایش. JSON Schema برای کلیدهای `x-hk-*` جایی ندارد."""
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": entity_type,
        "type": "object",
        "additionalProperties": False,
        "properties": {f.code: _property(f, f.code in read_only) for f in fields},
        "required": [f.code for f in fields if f.is_required],
    }


def _property(field: CustomFieldDef, read_only: bool) -> dict[str, Any]:
    active = [o for o in field.options if o.is_active]
    shape: dict[str, Any]
    match field.data_type:
        case DataType.TEXT | DataType.LONG_TEXT:
            shape = {"type": "string", "maxLength": field.length_limit}
        case DataType.INT:
            shape = {"type": "integer"} | _bounds(field, math.ceil, math.floor)
        case DataType.DECIMAL:
            shape = {"type": "string", "pattern": rf"^{_DECIMAL_RE.pattern}$"} | {
                f"x-hk-{name}": value for name, value in _bounds(field, _plain, _plain).items()
            }
        case DataType.BOOL:
            shape = {"type": "boolean"}
        case DataType.DATE:
            shape = {"type": "string", "format": "date"}
        case DataType.ENUM:
            shape = {"type": "string", "enum": [o.code for o in active]}
        case DataType.MULTI_ENUM:
            items = {"type": "string", "enum": [o.code for o in active]}
            shape = {"type": "array", "uniqueItems": True, "items": items}
        case DataType.REF:
            shape = {"type": "string", "format": "uuid", "x-hk-ref": field.ref_entity}
    shape |= {"title": field.label_fa, "x-hk-type": field.data_type.value, "x-hk-label-en": field.label_en}
    if active:
        shape["x-hk-options"] = [{"code": o.code, "label_fa": o.label_fa, "label_en": o.label_en} for o in active]
    if field.default_value is not None:
        shape["default"] = field.default_value
    if read_only:
        shape["readOnly"] = True
    return shape


def _bounds[T](field: CustomFieldDef, lowest: Callable[[Decimal], T], highest: Callable[[Decimal], T]) -> dict[str, T]:
    """محدودهٔ فرم؛ برای عدد صحیح نزدیک‌ترین عدد درون بازه، تا فرم مقداری را که سرور رد می‌کند نپذیرد."""
    bounds = {}
    if field.min_value is not None:
        bounds["minimum"] = lowest(field.min_value)
    if field.max_value is not None:
        bounds["maximum"] = highest(field.max_value)
    return bounds


def _plain(value: Decimal) -> str:
    return format(value, "f")
