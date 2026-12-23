"""کاتالوگ خطای زمان اجرا (R-ERR، ۰۱ §۵-۲۲-۲).

`ErrorCode` از `kernel/errors.yaml` و `<module>/api/errors/*.yaml` تولید می‌شود (`hk codegen errors`)؛ متن‌ها، وضعیت
HTTP و نگاشت پیام‌های پایگاه داده همین‌جا از همان فایل‌ها خوانده می‌شوند. کاتالوگ نادرست یعنی فرایند بالا نمی‌آید. کاتالوگ
فقط‌افزودنی است (INV-API-05).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hesabketab.kernel.canonical import json_ready
from hesabketab.kernel.http.error_catalog import (
    CODE_RE,
    PLACEHOLDER_RE,
    Category,
    ErrorCatalogError,
    ErrorDef,
    lint,
    load_defs,
)
from hesabketab.kernel.http.error_codes import ErrorCode
from hesabketab.kernel.text.digits import group_digits, to_persian_digits

__all__ = [
    "ALIASES",
    "CATALOG",
    "CODE_RE",
    "Category",
    "ErrorCatalogError",
    "ErrorCode",
    "ErrorDef",
    "FieldError",
    "ProblemError",
    "encode_params",
    "render_detail",
]

_PYTHON_TYPES: Mapping[str, type | tuple[type, ...]] = {
    "string": str,
    "integer": int,
    "boolean": bool,
    "amount": Decimal,
    "date": date,
    "datetime": datetime,
    "uuid": UUID,
    "list": (list, tuple),
    "object": Mapping,
}


def _load() -> tuple[dict[ErrorCode, ErrorDef], dict[str, ErrorCode]]:
    defs = load_defs(Path(__file__).resolve().parents[2])
    problems = lint(defs)
    real = {d.code: d for d in defs if d.alias_of is None}
    if set(real) != {c.value for c in ErrorCode}:
        problems.append("ErrorCode is stale: run `hk codegen errors`")
    if problems:
        raise ErrorCatalogError("\n".join(problems))
    aliases = {d.code: ErrorCode(d.alias_of) for d in defs if d.alias_of is not None}
    return {ErrorCode(code): d for code, d in real.items()}, aliases


CATALOG: Mapping[ErrorCode, ErrorDef]
ALIASES: Mapping[str, ErrorCode]  # نام منسوخ → کد کنونی؛ هرگز صادر نمی‌شود
CATALOG, ALIASES = _load()


def _type_matches(value: object, kind: str) -> bool:
    if kind == "integer" and isinstance(value, bool):
        return False
    if kind == "date" and isinstance(value, datetime):
        return False
    return isinstance(value, _PYTHON_TYPES[kind])


def encode_params(code: ErrorCode, params: Mapping[str, Any]) -> dict[str, Any]:
    """مقدارهای params به شکل JSON، پس از سنجش با نوع اعلام‌شده در کاتالوگ (مبلغ رشته است، نه عدد)."""
    definition = CATALOG[code]
    for name, value in params.items():
        kind = definition.params.get(name)
        if kind is None:
            raise ValueError(f"{code.value}: parameter {name!r} is not declared in the catalogue")
        if value is not None and not _type_matches(value, kind):
            raise ValueError(f"{code.value}: parameter {name!r} must be {kind}, not {type(value).__name__}")
    texts = definition.title_fa + definition.title_en + definition.detail_fa + definition.detail_en
    missing = set(PLACEHOLDER_RE.findall(texts)) - {k for k, v in params.items() if v is not None}
    if missing:
        raise ValueError(f"{code.value}: missing parameters {sorted(missing)}")
    return {k: json_ready(v) for k, v in params.items()}


def render_detail(code: ErrorCode, lang: str, params: Mapping[str, Any]) -> str:
    """متن `detail` با مقدار جاهای خالی؛ فارسی با رقم فارسی و جداکنندهٔ هزارگان."""
    definition = CATALOG[code]

    def value_of(name: str) -> str:
        raw = params[name]
        text = group_digits(raw) if definition.params[name] == "amount" else str(raw)
        if lang == "en":
            return text
        return to_persian_digits(text.replace(",", "٬").replace(".", "٫") if text != str(raw) else text)

    return PLACEHOLDER_RE.sub(lambda m: value_of(m[1]), definition.detail(lang))


class FieldError(BaseModel):
    """خطای یک فیلد؛ `pointer` همان JSON Pointer (RFC 6901) در بدنهٔ درخواست است.

    `code` از کاتالوگ است. `detail` خالی هنگام ساخت پاسخ با متن همان کد به زبان کاربر پر می‌شود.
    """

    # پیش‌فرض خالی فقط برای سازنده است؛ در پاسخ همهٔ فیلدها هستند و قرارداد OpenAPI هم همین را می‌گوید
    model_config = ConfigDict(frozen=True, json_schema_serialization_defaults_required=True)

    pointer: str
    code: str
    detail: str = ""


class ProblemError(Exception):
    """خطای دامنه یا kernel که به problem+json تبدیل می‌شود.

    تنها راه گزارش خطا به کلاینت است؛ دامنه و سرویس هرگز `HTTPException` نمی‌سازند.
    """

    def __init__(
        self,
        code: ErrorCode,
        *,
        params: Mapping[str, Any] | None = None,
        errors: Sequence[FieldError] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(code.value)
        self.code = code
        self.params = encode_params(code, params or {})
        self.errors = list(errors) if errors is not None else None
        self.headers = dict(headers or {})
