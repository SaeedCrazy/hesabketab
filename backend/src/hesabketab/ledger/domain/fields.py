"""نوع فیلدهای مشترک ورودی دادهٔ پایهٔ دفتر کل؛ الگوها همان CHECKهای جدول‌اند."""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import AfterValidator, BeforeValidator, Field, StrictInt

from hesabketab.ledger.domain.words import code_text, one_line, reason_text

__all__ = [
    "AccountCode",
    "AccountRole",
    "CatalogCode",
    "Currency",
    "DimensionCode",
    "Identifier",
    "LevelNo",
    "ModuleName",
    "Name",
    "NameList",
    "Note",
    "Reason",
    "YearCode",
    "names_of",
]


def _published(pattern: str) -> dict[str, Any]:
    """الگوی فیلد در سند API؛ pydantic الگوی پس از `BeforeValidator` و قاعدهٔ درون تابع را در سند نمی‌آورد."""
    return {"pattern": pattern}


_DIGITS = "0-9۰-۹٠-٩"  # رقم فارسی و عربی هم پذیرفته و لاتین ذخیره می‌شود

Name = Annotated[
    str,
    Field(min_length=1, max_length=200, json_schema_extra=_published(r"^[^\u0000-\u001f\u007f-\u009f]+$")),
    AfterValidator(one_line),
]
Reason = Annotated[str, Field(min_length=5, max_length=500), AfterValidator(reason_text)]
Note = Annotated[str, Field(min_length=1, max_length=1000)]
AccountCode = Annotated[
    str,
    BeforeValidator(code_text),
    Field(
        max_length=40,
        pattern=r"^[0-9A-Za-z._-]{1,40}$",
        json_schema_extra=_published(rf"^[{_DIGITS}A-Za-z._-]{{1,40}}$"),
    ),
]
AccountRole = Annotated[str, Field(max_length=41, pattern=r"^[A-Z][A-Z0-9_]{1,40}$")]
DimensionCode = Annotated[
    str,
    BeforeValidator(code_text),
    Field(
        max_length=40,
        pattern=r"^[0-9A-Za-z._/-]{1,40}$",
        json_schema_extra=_published(rf"^[{_DIGITS}A-Za-z._/-]{{1,40}}$"),
    ),
]
YearCode = Annotated[
    str,
    BeforeValidator(code_text),
    Field(
        max_length=20,
        pattern=r"^[0-9A-Za-z._-]{1,20}$",
        json_schema_extra=_published(rf"^[{_DIGITS}A-Za-z._-]{{1,20}}$"),
    ),
]
CatalogCode = Annotated[str, Field(max_length=80, pattern=r"^[a-z][a-z0-9_.]{1,79}$")]  # کد قالب، کلید نگاشت
Identifier = Annotated[str, Field(max_length=41, pattern=r"^[a-z][a-z0-9_]{1,40}$")]  # کد نوع بُعد، نوع نرخ
ModuleName = Annotated[str, Field(max_length=31, pattern=r"^[a-z][a-z0-9_]{1,30}$")]
Currency = Annotated[str, Field(min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")]
LevelNo = Annotated[StrictInt, Field(ge=1, le=9)]
# یک پارامتر query دو بار پذیرفته نمی‌شود (INV-API-08)؛ فهرست با ویرگول می‌آید
NameList = Annotated[str, Field(max_length=2000, pattern=r"^[a-z][a-z0-9_.]{0,79}(,[a-z][a-z0-9_.]{0,79}){0,99}$")]


def names_of(names: str | None) -> list[str] | None:
    return None if names is None else names.split(",")
