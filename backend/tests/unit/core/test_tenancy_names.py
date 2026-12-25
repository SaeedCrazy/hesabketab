"""نام، کد و شناسهٔ قانونی شرکت و شعبه: رقم فارسی پذیرفته و نام نادیدنی رد می‌شود."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from hesabketab.core.api.tenancy_companies import BranchCreate, CompanyCreate, CompanyPatch
from hesabketab.kernel.ids import uuid7

INVISIBLE = [
    "",
    " ",
    "\u200c",
    "\u200b\u200d",
    "\u00a0\u2003",
    "\u3164",
    "\u2800\u2800",
    "\u115f",
    "\u0301",
    "\u064e",
    "\u202e",
]


@pytest.mark.parametrize("name", INVISIBLE)
def test_an_empty_or_invisible_name_is_refused(name: str) -> None:
    for build in (
        lambda: CompanyCreate(code="a", name=name),
        lambda: CompanyCreate(code="a", name="نمونه", legal_name=name),
        lambda: CompanyPatch(name=name),
        lambda: BranchCreate(company_id=uuid7(), code="a", name=name),
    ):
        with pytest.raises(ValidationError):
            build()


def test_names_are_normalised_and_keep_their_visible_half_space() -> None:
    assert CompanyCreate(code="a", name="فروشگاه كفش").name == "فروشگاه کفش"
    assert CompanyCreate(code="a", name="Café ۱").name == "Café ۱"
    assert len(CompanyCreate(code="a", name="ن" * 200).name) == 200
    with pytest.raises(ValidationError):
        CompanyCreate(code="a", name="ن" * 201)


@pytest.mark.parametrize(("typed", "stored"), [("۱۲", "12"), (" Shop-1 ", "Shop-1"), ("a_b", "a_b")])
def test_codes_are_short_latin_words(typed: str, stored: str) -> None:
    assert CompanyCreate(code=typed, name="نمونه").code == stored


@pytest.mark.parametrize("code", ["شعبه", "-a", "_a", "a b", "a" * 33, "a.b"])
def test_other_codes_are_refused(code: str) -> None:
    with pytest.raises(ValidationError):
        CompanyCreate(code=code, name="نمونه")


def test_the_national_id_belongs_to_the_kind_of_person() -> None:
    legal = CompanyCreate(code="a", name="نمونه", national_id="۱۰۳۸۰۲۸۴۷۹۰")
    assert legal.national_id == "10380284790"
    person = CompanyCreate(code="a", name="نمونه", entity_type="natural", national_id="0499370899")
    assert person.national_id == "0499370899"
    for wrong in (
        {"entity_type": "natural", "national_id": "10380284790"},
        {"entity_type": "legal", "national_id": "0499370899"},
        {"entity_type": "legal", "national_id": "10380284791"},
        {"entity_type": "legal", "national_id": "11111111111"},
        {"entity_type": "natural", "national_id": "0499370898"},
    ):
        with pytest.raises(ValidationError):
            CompanyCreate.model_validate({"code": "a", "name": "نمونه", **wrong})


def test_the_economic_code_has_11_or_14_digits() -> None:
    assert CompanyCreate(code="a", name="نمونه", economic_code="۱۰۳۸-۰۲۸۴-۷۹۰").economic_code == "10380284790"
    for wrong in ("123", "1" * 12, "abcdefghijk"):
        with pytest.raises(ValidationError):
            CompanyCreate(code="a", name="نمونه", economic_code=wrong)
