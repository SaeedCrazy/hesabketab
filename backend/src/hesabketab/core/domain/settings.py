"""قاعده‌های تنظیم بی پایگاه داده (۰۲ §۵.۹): درستی مقدار، مقدار مؤثر و طرح JSON.

منبع حقیقت تریگر `core.setting_value_guard` و تابع `core.setting_effective` است. این‌جا همتای پایتون آن‌هاست: خطای روشن
پیش از نوشتن، و ساختن صفحهٔ «همهٔ تنظیم‌ها با منبع هر کدام» با یک بار خواندن. آزمون‌های ویژگی دو طرف را با هم می‌سنجند.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID

__all__ = [
    "MAX_JSON_BYTES",
    "SCHEMA_KEYWORDS",
    "SECRET_MASK",
    "Effective",
    "Level",
    "SettingDefinition",
    "SettingScope",
    "Source",
    "StoredSetting",
    "effective",
    "schema_problems",
    "value_problems",
]

SECRET_MASK = "***"  # noqa: S105 — نمای مقدار پنهان، نه راز
MAX_JSON_BYTES = 8 * 1024
_DEFAULT_TEXT = 1000
_DECIMAL_RE = re.compile(r"-?[0-9]{1,20}(\.[0-9]{1,12})?")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_SECRET_REF_RE = re.compile(r"secret://[a-z0-9/_.-]{1,200}")


class Level(StrEnum):
    TENANT = "tenant"
    COMPANY = "company"
    BRANCH = "branch"
    USER = "user"


class Source(StrEnum):
    """مقدار مؤثر از کجا آمده است."""

    DEFAULT = "default"
    PLATFORM = "platform"  # سقف پلتفرم: یا کسی چیزی نگذاشته، یا مقدار گذاشته از سقف بیشتر است
    TENANT = "tenant"
    COMPANY = "company"
    BRANCH = "branch"
    USER = "user"


@dataclass(frozen=True, slots=True)
class SettingScope:
    level: Level
    company_id: UUID | None = None
    branch_id: UUID | None = None
    user_id: UUID | None = None

    @property
    def is_complete(self) -> bool:
        """همان CHECK جدول `core.setting_value`."""
        given = (self.company_id is not None, self.branch_id is not None, self.user_id is not None)
        return (
            given
            == {
                Level.TENANT: (False, False, False),
                Level.COMPANY: (True, False, False),
                Level.BRANCH: (True, True, False),
                Level.USER: (False, False, True),
            }[self.level]
        )


@dataclass(frozen=True, slots=True)
class SettingDefinition:
    """ردیف `core.setting_def`."""

    key: str
    module: str
    value_type: str
    enum_values: tuple[str, ...] | None
    min_value: Decimal | None
    max_value: Decimal | None
    max_length: int | None
    json_schema: Mapping[str, Any] | None
    allowed_levels: frozenset[Level]
    default_value: Any
    read_permission: str | None
    write_permission: str
    description_key: str
    is_deprecated: bool
    platform_cap_key: str | None

    @property
    def is_secret(self) -> bool:
        return self.value_type == "secret_ref"


@dataclass(frozen=True, slots=True)
class StoredSetting:
    """ردیف `core.setting_value`."""

    id: UUID
    key: str
    scope: SettingScope
    value: Any
    row_version: int


@dataclass(frozen=True, slots=True)
class Effective:
    value: Any
    source: Source


def value_problems(definition: SettingDefinition, value: Any) -> list[str]:
    """نشانی هر جای نادرست درون مقدار (`""` یعنی خود مقدار). فهرست خالی یعنی پذیرفتنی است."""
    match definition.value_type:
        case "bool":
            ok = isinstance(value, bool)
        case "int" | "duration_s":
            ok = isinstance(value, int) and not isinstance(value, bool)
            ok = ok and (definition.value_type == "int" or value >= 0) and _in_range(definition, Decimal(value))
        case "decimal":
            ok = isinstance(value, str) and _DECIMAL_RE.fullmatch(value) is not None
            ok = ok and _in_range(definition, Decimal(value))
        case "text":
            ok = isinstance(value, str) and len(value) <= (definition.max_length or _DEFAULT_TEXT)
        case "enum":
            ok = isinstance(value, str) and value in (definition.enum_values or ())
        case "date":
            ok = isinstance(value, str) and _is_date(value)
        case "secret_ref":
            ok = isinstance(value, str) and _SECRET_REF_RE.fullmatch(value) is not None
        case "json":
            if _has_float(value):  # عدد اعشاری در JSON رشته است
                return [""]
            return [] if definition.json_schema is None else list(schema_problems(definition.json_schema, value))
        case other:
            raise ValueError(f"{definition.key}: unknown setting type {other!r}")
    return [] if ok else [""]


def _has_float(value: Any) -> bool:
    if isinstance(value, dict):
        return any(map(_has_float, value.values()))
    return any(map(_has_float, value)) if isinstance(value, list) else isinstance(value, float)


def _in_range(definition: SettingDefinition, number: Decimal) -> bool:
    low, high = definition.min_value, definition.max_value
    return (low is None or number >= low) and (high is None or number <= high)


def _is_date(text: str) -> bool:
    if not _DATE_RE.fullmatch(text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


_ORDER = (Level.USER, Level.BRANCH, Level.COMPANY, Level.TENANT)


def effective(
    definition: SettingDefinition,
    stored: Iterable[StoredSetting],
    *,
    cap: int | None,
    company_id: UUID | None = None,
    branch_id: UUID | None = None,
    user_id: UUID | None = None,
) -> Effective:
    """کاربر، بعد شعبه، شرکت، مستأجر و پیش‌فرض؛ با سقف پلتفرم کمینهٔ آن و سقف (INV-SET-03).

    `cap` سقف جاری پلتفرم برای همین تنظیم است (None: سقفی نیست).
    """
    own = {Level.USER: user_id, Level.BRANCH: branch_id, Level.COMPANY: company_id}

    def applies(scope: SettingScope) -> bool:
        if scope.level is Level.TENANT:
            return True
        ids = {Level.USER: scope.user_id, Level.BRANCH: scope.branch_id, Level.COMPANY: scope.company_id}
        return own[scope.level] is not None and ids[scope.level] == own[scope.level]

    by_level = {s.scope.level: s for s in stored if s.key == definition.key and applies(s.scope)}
    chosen = next((by_level[level] for level in _ORDER if level in by_level), None)
    if definition.platform_cap_key is not None and cap is not None and (chosen is None or chosen.value > cap):
        return Effective(cap, Source.PLATFORM)
    if chosen is None:
        return Effective(definition.default_value, Source.DEFAULT)
    return Effective(chosen.value, Source(chosen.scope.level.value))


# ---------------------------------------------------------------- طرح JSON

# زیرمجموعه‌ای که کاتالوگ به کار می‌برد؛ آزمون قرارداد هر کلیدواژهٔ دیگری را در یک تعریف رد می‌کند
SCHEMA_KEYWORDS = frozenset(
    {
        "additionalProperties",
        "enum",
        "items",
        "maxItems",
        "maxLength",
        "maximum",
        "minItems",
        "minimum",
        "pattern",
        "properties",
        "required",
        "type",
        "uniqueItems",
    }
)
_JSON_TYPES: Mapping[str, tuple[type, ...]] = {
    "object": (dict,),
    "array": (list,),
    "string": (str,),
    "integer": (int,),
    "boolean": (bool,),
}


def schema_problems(schema: Mapping[str, Any], value: Any, path: str = "") -> Iterator[str]:
    """نشانی (JSON Pointer) هر جایی از `value` که با `schema` نمی‌خواند."""
    if unknown := schema.keys() - SCHEMA_KEYWORDS:
        raise ValueError(f"unsupported JSON schema keywords: {sorted(unknown)}")
    kind = schema.get("type")
    if kind is not None and (
        not isinstance(value, _JSON_TYPES[kind]) or (kind == "integer" and isinstance(value, bool))
    ):
        yield path
        return
    if "enum" in schema and value not in schema["enum"]:
        yield path
    match value:
        case bool():
            pass
        case str():
            if len(value) > schema.get("maxLength", len(value)) or not _matches(schema.get("pattern"), value):
                yield path
        case int():
            if not schema.get("minimum", value) <= value <= schema.get("maximum", value):
                yield path
        case list():
            yield from _array_problems(schema, value, path)
        case dict():
            yield from _object_problems(schema, value, path)
        case _:
            pass


def _matches(pattern: str | None, value: str) -> bool:
    """`$` در JSON Schema پایان متن است؛ در پایتون پیش از سطر تازهٔ آخر هم می‌نشیند."""
    if pattern is None:
        return True
    if pattern.endswith("$") and not pattern.endswith("\\$"):
        pattern = pattern[:-1] + r"\Z"
    return re.search(pattern, value) is not None


def _array_problems(schema: Mapping[str, Any], value: Sequence[Any], path: str) -> Iterator[str]:
    size = len(value)
    if not schema.get("minItems", 0) <= size <= schema.get("maxItems", size) or (
        schema.get("uniqueItems") and any(item in value[:i] for i, item in enumerate(value))
    ):
        yield path
    for index, item in enumerate(value[: schema.get("maxItems", size)]):
        yield from schema_problems(schema.get("items", {}), item, f"{path}/{index}")


def _object_problems(schema: Mapping[str, Any], value: Mapping[str, Any], path: str) -> Iterator[str]:
    fields = schema.get("properties", {})
    yield from (f"{path}/{name}" for name in schema.get("required", ()) if name not in value)
    for name, inner in value.items():
        if name in fields:
            yield from schema_problems(fields[name], inner, f"{path}/{name}")
        elif schema.get("additionalProperties") is False:
            yield path
