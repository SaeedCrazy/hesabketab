"""INV-TXT-02: نرمال‌ساز خودتوان است و خروجی‌اش هیچ نویسهٔ پنهان یا شکل عربی ندارد."""

from __future__ import annotations

import itertools
import re

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from hesabketab.kernel.text.digits import to_latin_digits, to_persian_digits
from hesabketab.kernel.text.normalize import fa_normalize_ident, fa_normalize_text, fa_search_key

pytestmark = pytest.mark.inv("INV-TXT-02")

# الفبایی که همهٔ قاعده‌ها را می‌سازد: شکل عربی، سه نوع رقم، نیم‌فاصله، فاصله‌ها، کشیده، اعراب، جهت‌نما و ترکیب‌ها
TRICKY = "".join(
    map(
        chr,
        [
            *(0x064A, 0x0649, 0x0643, 0x06C1, 0x06CC, 0x06A9, 0x0647, 0x0627, 0x0628, 0x0622, 0x0623, 0x0624, 0x0629),
            *range(0x0660, 0x066A),
            *range(0x06F0, 0x06FA),
            *(0x200C, 0x200B, 0x200E, 0x200F, 0x202E, 0x2066, 0xFEFF, 0xAD, 0x061C, 0x0640),
            *(0x064B, 0x064E, 0x0651, 0x0654, 0x0670, 0x06D6, 0xFE77, 0x4A, 0x0301, 0x030C),
            *(0x20, 0x09, 0x0A, 0x0D, 0x0B, 0xA0, 0x2009, 0x3000, 0x85, 0x2028),
            *(0xFEFB, 0xFDFC, 0xFF21, 0x0130, 0xDF, 0xFB01, 0x41, 0x7A, 0x37, 0x2D),
        ],
    )
)
texts = st.one_of(st.text(TRICKY, max_size=40), st.text(max_size=40))
HIDDEN = re.compile("[\u0640\u061c\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069\ufeff\u00ad\r\t]")


# حذف کشیده، نیم‌فاصله یا نویسهٔ پنهان دو اعراب را با ترتیب نامتعارف کنار هم می‌آورد؛ «J» کوچک ترکیب تازه می‌سازد
@example("\u064e\u0640\u064b")
@example("\u0651\u0640\u064e")
@example("\u0670\u0640\u06d6")
@example("\u0651\u200c\u064e")
@example("\u0651\ufe77")
@example("\u0627\u0640\u0654")
@example("J\u030c")
@given(texts)
def test_property_idempotent(value: str) -> None:
    for normalize in (fa_normalize_text, fa_normalize_ident, fa_search_key):
        once = normalize(value)
        assert normalize(once) == once


def test_idempotent_for_every_short_combination() -> None:
    """همهٔ رشته‌های تا سه نویسه از الفبای بالا، چون نمونهٔ تصادفی این ترکیب‌ها را کم می‌بیند."""
    alphabet = sorted(set(TRICKY))
    broken = [
        ascii(value)
        for size in (1, 2, 3)
        for value in map("".join, itertools.product(alphabet, repeat=size))
        for normalize in (fa_normalize_text, fa_normalize_ident, fa_search_key)
        if normalize(once := normalize(value)) != once
    ]
    assert broken == []


@given(texts)
def test_property_text_output_is_clean(value: str) -> None:
    text = fa_normalize_text(value)
    assert not HIDDEN.search(text)
    assert not set("\u064a\u0649\u0643\u0660\u0665") & set(text)
    assert "\u200c\u200c" not in text
    assert "\n\n\n" not in text
    assert text == text.strip(" \n\u200c")


@given(texts)
def test_property_identifier_is_one_ascii_digit_line(value: str) -> None:
    ident = fa_normalize_ident(value)
    assert not re.search("[\u06f0-\u06f9\u0660-\u0669\u200c\n]", ident)
    assert "  " not in ident


@given(texts)
def test_property_search_key_ignores_representation(value: str) -> None:
    """همان متن با شکل عربی، رقم فارسی و اعراب همان کلید را می‌دهد."""
    disguised = value.replace("\u06cc", "\u064a").replace("\u06a9", "\u0643").replace("\u0628", "\u0628\u064e")
    assert fa_search_key(disguised) == fa_search_key(value)


@given(st.from_regex(r"\A-?[0-9]{1,20}(\.[0-9]{1,4})?\Z"))
def test_property_digits_round_trip(value: str) -> None:
    assert to_latin_digits(to_persian_digits(value)) == value
