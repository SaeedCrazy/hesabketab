"""الگوی شماره، پیشوند دستگاه و متن شماره بی پایگاه داده (INV-NUM-04، INV-NUM-08)."""

from __future__ import annotations

from datetime import date
from uuid import UUID, uuid4

import pytest

from hesabketab.core.domain.labels import one_line
from hesabketab.core.domain.numbering import (
    Codes,
    ResetPolicy,
    SeriesScope,
    bake_pattern,
    formatted_matches,
    pattern_problem,
    period_key,
    period_matches,
    render_number,
    render_template,
)

COMPANY, BRANCH, DEVICE = SeriesScope.COMPANY, SeriesScope.BRANCH, SeriesScope.DEVICE
CODES = Codes("INV", "MAIN", "B1")


@pytest.mark.parametrize(
    ("pattern", "scope", "refused"),
    [
        ("{seq}", COMPANY, False),
        ("{prefix}/{company}/{fy}-{seq:6}", COMPANY, False),
        ("{jy2}{jm}-{seq:4}", COMPANY, False),
        ("فروش-{gy}-{seq}", COMPANY, False),
        ("{branch}-{seq}", BRANCH, False),
        ("بی‌شماره", COMPANY, True),
        ("{seq}-{seq:3}", COMPANY, True),
        ("{seq:0}", COMPANY, True),
        ("{seq:100}", COMPANY, True),
        ("{month}-{seq}", COMPANY, True),
        ("{{jy}}-{seq}", COMPANY, True),
        ("{device}-{seq}", COMPANY, True),  # این سری دستگاهی ندارد
        ("{device}-{seq}", DEVICE, True),  # کد دستگاه باید درون الگو نشسته باشد
        ("۱۴۰۵-{seq}", COMPANY, True),  # رقم فارسی کار صفحه است
        ("a\n{seq}", COMPANY, True),
        ("", COMPANY, True),
        ("x" * 75 + "{seq}", COMPANY, False),
        ("x" * 76 + "{seq}", COMPANY, True),
        ("x" * 70 + "{seq:40}", COMPANY, True),  # شماره از ۱۰۰ نویسه بلندتر می‌شد
        ("K1-{jy}-{seq}", DEVICE, False),
        ("{prefix}-{seq:5}", DEVICE, False),
        ("{seq}", DEVICE, True),
        ("{jy}-{seq}", DEVICE, True),  # همهٔ صندوق‌ها یک شماره می‌ساختند
        ("{company}-{seq}", DEVICE, True),
        ("K1{seq}", DEVICE, True),  # K1 با ۱ و K با ۱۱ یک متن می‌شدند
        ("K1-{jy}{seq}", DEVICE, True),
        ("K{seq}", DEVICE, False),
        ("-{seq}K1", DEVICE, True),  # پیشوند باید پیش از عدد باشد
    ],
)
@pytest.mark.inv("INV-NUM-04", "INV-NUM-08")
def test_which_patterns_are_accepted(pattern: str, scope: SeriesScope, refused: bool) -> None:
    assert pattern_problem(pattern, scope, CODES) is refused


@pytest.mark.inv("INV-NUM-04")
def test_a_branch_token_needs_a_branch() -> None:
    assert pattern_problem("{branch}-{seq}", COMPANY, Codes("", "MAIN"))
    assert not pattern_problem("{branch}-{seq}", BRANCH, CODES)


@pytest.mark.inv("INV-NUM-08")
def test_a_device_pattern_carries_its_codes_as_text() -> None:
    assert bake_pattern("{prefix}{device}-{branch}-{jy}-{seq:4}", CODES, "K1") == "INVK1-B1-{jy}-{seq:4}"
    assert bake_pattern("{company}-{seq}", Codes("", "{seq}"), None) == "seq-{seq}"  # کد شرکت توکن تازه نمی‌سازد


@pytest.mark.parametrize(
    ("template", "value", "text"),
    [("{seq}", 7, "7"), ("{seq:4}", 7, "0007"), ("{seq:4}", 12345, "12345"), ("1405-{seq:2}/A", 99, "1405-99/A")],
)
def test_number_render_vectors(template: str, value: int, text: str) -> None:
    assert render_number(template, value) == text


@pytest.mark.parametrize("template", ["", "x", "{seq}{seq}", "{jy}-{seq}", "{seq:0}"])
def test_a_template_with_open_tokens_is_never_rendered(template: str) -> None:
    with pytest.raises(ValueError, match="exactly one"):
        render_number(template, 1)


def test_the_template_takes_the_jalali_parts_of_the_document_date() -> None:
    pattern = "{prefix}|{company}|{branch}|{fy}|{jy}|{jy2}|{jm}|{gy}|{seq:3}"
    assert render_template(pattern, CODES, date(2026, 3, 20), "FY-04") == "INV|MAIN|B1|FY-04|1404|04|12|2026|{seq:3}"
    assert render_template(pattern, CODES, date(2026, 3, 21), "1405") == "INV|MAIN|B1|1405|1405|05|01|2026|{seq:3}"
    with pytest.raises(ValueError, match="fy"):
        render_template("{fy}-{seq}", CODES, date(2026, 3, 21))


@pytest.mark.inv("INV-NUM-04")
@pytest.mark.parametrize(
    ("day", "year", "month"),
    [
        (date(2025, 3, 20), "jy:1403", "jm:1403-12"),  # ۳۰ اسفند سال کبیسه
        (date(2025, 3, 21), "jy:1404", "jm:1404-01"),
        (date(2026, 3, 20), "jy:1404", "jm:1404-12"),  # ۲۹ اسفند سال عادی
        (date(2026, 3, 21), "jy:1405", "jm:1405-01"),
        (date(2021, 3, 20), "jy:1399", "jm:1399-12"),  # ۳۰ اسفند ۱۳۹۹ کبیسه
        (date(2021, 3, 21), "jy:1400", "jm:1400-01"),
    ],
)
def test_the_period_turns_at_nowruz(day: date, year: str, month: str) -> None:
    assert period_key(ResetPolicy.JALALI_YEAR, day) == year
    assert period_key(ResetPolicy.JALALI_MONTH, day) == month
    assert period_key(ResetPolicy.NEVER, day) == "all"


@pytest.mark.inv("INV-NUM-04")
def test_a_period_key_belongs_to_one_policy() -> None:
    fiscal = f"fy:{uuid4()}"
    keys = {
        ResetPolicy.NEVER: "all",
        ResetPolicy.FISCAL_YEAR: fiscal,
        ResetPolicy.JALALI_YEAR: "jy:1405",
        ResetPolicy.JALALI_MONTH: "jm:1405-07",
    }
    for policy in ResetPolicy:
        assert [p for p, key in keys.items() if period_matches(policy, key)] == [policy]
    for wrong in ("jm:1405-13", "jm:1405-00", "jy:۱۴۰۵", "jy:1405\n", "fy:", "ALL", f"fy:{str(uuid4()).upper()}x"):
        assert not any(period_matches(policy, wrong) for policy in ResetPolicy)
    with pytest.raises(ValueError, match="fiscal year"):
        period_key(ResetPolicy.FISCAL_YEAR, date(2026, 3, 21))
    assert period_key(ResetPolicy.FISCAL_YEAR, date(2026, 3, 21), UUID(int=5)) == f"fy:{UUID(int=5)}"


@pytest.mark.parametrize(
    ("pattern", "key", "value", "text", "accepted"),
    [
        ("K1-{jy}-{seq}", "jy:1405", 7, "K1-1405-7", True),
        ("K1-{jy}-{seq}", "jy:1405", 7, "K1-1405-8", False),
        ("K1-{jy}-{seq}", "jy:1405", 7, "K1-1404-7", False),  # سال چاپ‌شده دورهٔ دیگری است
        ("K1-{jy}-{seq}", "jy:1405", 7, "K2-1405-7", False),
        ("K1-{jy}-{seq:4}", "jy:1405", 7, "K1-1405-0007", True),
        ("K1-{jy}-{seq:4}", "jy:1405", 7, "K1-1405-7", False),
        ("K1-{jy2}{jm}-{seq}", "jm:1405-07", 3, "K1-0507-3", True),
        ("K1-{jy2}{jm}-{seq}", "jm:1405-07", 3, "K1-0508-3", False),
        ("K1-{jm}-{seq}", "jy:1405", 3, "K1-13-3", False),
        ("K1-{jm}-{seq}", "jy:1405", 3, "K1-12-3", True),
        ("K1-{gy}-{seq}", "all", 3, "K1-2026-3", True),
        ("K1.-{seq}", "all", 3, "K1x-3", False),  # نقطه حرف است، نه نشان regex
        ("K1-{seq}", "all", 3, "K1-3\n", False),
        ("K1-{seq}", "all", 3, "K1-۳", False),
    ],
)
@pytest.mark.inv("INV-NUM-06")
def test_the_printed_text_is_the_recorded_number(pattern: str, key: str, value: int, text: str, accepted: bool) -> None:
    assert formatted_matches(pattern, CODES, key, value, text) is accepted


@pytest.mark.parametrize(
    ("code", "printed"),
    [
        ("B1", "B1"),
        ("مرکزی", "مرکزی"),
        ("T\u202e1", "T1"),  # جهت‌گردان
        ("T\u200b\u20661\x01\n", "T1"),
        ("شعبه ۱۲", "شعبه 12"),
        ("\u0663", "3"),
        ("{seq}", "seq"),
    ],
)
@pytest.mark.inv("INV-NUM-08")
def test_only_visible_text_and_latin_digits_reach_a_number(code: str, printed: str) -> None:
    template = render_template("{branch}-{seq}", Codes("", "MAIN", code), date(2026, 3, 21), None)
    assert render_number(template, 5) == f"{printed}-5"


@pytest.mark.parametrize("name", ["", "  ", "الف\nب", "الف\x01ب", "الف\x9fب", "الف\ue000ب"])
def test_a_name_is_one_line_of_visible_text(name: str) -> None:
    with pytest.raises(ValueError, match="one line"):
        one_line(name)


def test_a_name_keeps_the_joiners_of_persian_spelling() -> None:
    assert one_line(" مي\u200cخواهم \u202e") == "می\u200cخواهم"
