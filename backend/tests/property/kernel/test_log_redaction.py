"""INV-SEC-02: توکن، شمارهٔ کارت، شبا، موبایل و کد ملی کامل هرگز از لاگ رد نمی‌شوند (۰۱ §۵-۱۷)."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote, quote_plus, unquote_plus

import pytest
from hypothesis import given
from hypothesis import strategies as st

from hesabketab.kernel.observability.logging import RedactingFormatter, redact_sensitive, redact_text
from hesabketab.kernel.observability.pii import luhn_valid, national_id_valid, redact_pii, sheba_valid
from hesabketab.kernel.text.digits import to_latin_digits, to_persian_digits

ARABIC = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
NUMBERS = st.text("0123456789", min_size=1)
FILLER = st.text(st.characters(categories=["L", "P", "Zs"], exclude_characters="+[]*'\"\\"), max_size=20)


def digits(count: int) -> st.SearchStrategy[str]:
    return st.text("0123456789", min_size=count, max_size=count)


def _card(head: str) -> str:
    return next(f"{head}{d}" for d in range(10) if luhn_valid([int(c) for c in f"{head}{d}"]))


def _sheba(account: str) -> str:
    check = 98 - int(f"{account}182700") % 97
    return f"{check:02d}{account}"


def _national_id(head: str) -> str:
    rest = sum(int(d) * (10 - i) for i, d in enumerate(head)) % 11
    return f"{head}{rest if rest < 2 else 11 - rest}"


CARDS = digits(15).filter(lambda h: int(h) > 0).map(_card)
SHEBAS = digits(22).map(_sheba)
NATIONAL_IDS = digits(9).filter(lambda h: len(set(h)) > 1).map(_national_id)
MOBILES = digits(9).map(lambda tail: f"09{tail}")
SEPARATORS = st.sampled_from(["", " ", "-", "  ", " - ", "\u00a0", "\u200c", "\u202f", ".", "_", "/", "\u2013"])
SCRIPTS: tuple[Callable[[str], str], ...] = (str, to_persian_digits, lambda v: v.translate(ARABIC))


def grouped(value: str, sizes: tuple[int, ...], separator: str) -> str:
    parts, start = [], 0
    for size in sizes:
        parts.append(value[start : start + size])
        start += size
    return separator.join(parts)


@st.composite
def sensitive(draw: st.DrawFn) -> tuple[str, str]:
    """(مقدار حساس با رقم لاتین و بی جداکننده، همان‌طور که در متن می‌آید)."""
    separator = draw(SEPARATORS)
    match draw(st.sampled_from(["card", "sheba", "national_id", "mobile"])):
        case "card":
            value = draw(CARDS)
            shown = grouped(value, (4, 4, 4, 4), separator)
        case "sheba":
            value = draw(SHEBAS)
            shown = draw(st.sampled_from(["IR", "ir"])) + grouped(value, (2, 4, 4, 4, 4, 4, 2), separator)
        case "national_id":
            value = draw(NATIONAL_IDS)
            shown = grouped(value, (3, 6, 1), separator)
        case _:
            value = draw(MOBILES)
            shown = grouped(value, draw(st.sampled_from([(4, 3, 4), (4, 3, 2, 2), (4, 7)])), separator)
            match draw(st.sampled_from(["plain", "country", "area"])):
                case "country":
                    shown = draw(st.sampled_from(["+98", "0098", "+98 ", "98-"])) + shown[1:]
                case "area":
                    shown = f"({shown[:4]}){shown[4:]}"
                case _:
                    pass
    return value, draw(st.sampled_from(SCRIPTS))(shown)


def plain(text: str) -> str:
    """متن با رقم لاتین و بی هر جداکننده؛ کدگذاری نشانی هم باز می‌شود."""
    decoded = unquote_plus(unquote_plus(text))
    return re.sub(r"[\W_]", "", to_latin_digits(decoded))


def hidden(value: str) -> str:
    """بخشی که نباید در لاگ بماند: موبایل بی صفر آغازین، چون با ۹۸+ هم نوشته می‌شود."""
    return value[1:] if len(value) == 11 else value


@pytest.mark.inv("INV-SEC-02")
@given(secret=sensitive(), before=FILLER, after=FILLER)
def test_property_sensitive_patterns_redacted(secret: tuple[str, str], before: str, after: str) -> None:
    value, shown = secret
    for text in (f"{before} {shown} {after}", f"{before}/{shown}?{after}", f"{before}={shown},{after}"):
        assert hidden(value) not in plain(redact_text(text))
        event: dict[str, Any] = {"event": text, "extra": {"rows": [text, (text,)], shown: 1}, shown: text.encode()}
        logged = json.dumps(redact_sensitive(None, "info", event), ensure_ascii=False, default=str)
        assert hidden(value) not in plain(logged)


@pytest.mark.inv("INV-SEC-02")
@given(secret=sensitive(), before=FILLER, after=FILLER)
def test_property_encoded_text_is_redacted(secret: tuple[str, str], before: str, after: str) -> None:
    """مسیر و فرم کدشده (یک یا دو بار) و گریز JSON، همان شکل‌هایی که مرورگر و کتابخانه‌ها می‌سازند."""
    value, shown = secret
    text = f"{before} {shown} {after}"
    for encoded in (quote(text), quote_plus(text), quote(quote(text)), json.dumps(shown), repr(shown.encode())):
        assert hidden(value) not in plain(redact_text(f"GET /api/v1/parties/{encoded} failed"))


@pytest.mark.inv("INV-SEC-02")
@given(secret=sensitive(), before=FILLER)
def test_property_the_access_log_has_no_personal_data(secret: tuple[str, str], before: str) -> None:
    """رکورد واقعی `uvicorn.access`: query نوشته نمی‌شود و مسیر کدشده پوشانده می‌شود."""
    value, shown = secret
    formatter = RedactingFormatter("%(levelname)s [%(name)s] %(message)s")
    for encode in (quote, quote_plus):
        for target in (f"/api/v1/parties?q={encode(f'{before} {shown}')}&page=2", f"/api/v1/parties/{encode(shown)}"):
            args = ("127.0.0.1:5000", "GET", target, "1.1", 200)
            record = logging.LogRecord(
                "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d', args, None
            )
            line = formatter.format(record)
            assert hidden(value) not in plain(line)
            assert "page=2" not in line
            assert '"GET /api/v1/parties' in line
            assert line.endswith(' HTTP/1.1" 200')


@pytest.mark.inv("INV-SEC-02")
@given(value=st.one_of(CARDS, NATIONAL_IDS).filter(lambda v: v[0] != "0"))
def test_property_numbers_are_redacted_too(value: str) -> None:
    logged = redact_sensitive(None, "info", {"event": "x", "account": int(value)})
    assert value not in json.dumps(logged)


@pytest.mark.inv("INV-SEC-02")
@given(token=st.text("ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz0123456789-_", min_size=20, max_size=60))
def test_property_tokens_are_redacted(token: str) -> None:
    for text in (
        f"Authorization: Bearer {token}",
        f"GET /files?access_token={token}&x=1",
        f"{{'refresh_token': '{token}'}}",
        f"postgresql://hk_app:{token}@db/hk",
    ):
        assert token not in redact_text(text)
    assert token not in json.dumps(redact_sensitive(None, "info", {"event": "x", "session_token": token}))


@given(st.text(st.characters(categories=["L", "P", "Zs", "Nd"]), max_size=80))
def test_property_redaction_is_idempotent_and_total(text: str) -> None:
    once = redact_pii(text)
    assert redact_pii(once) == once


@given(value=st.integers(1, 10**15 - 1))
def test_property_ordinary_amounts_stay_readable(value: int) -> None:
    """مبلغ گروه‌بندی‌شده شکل هیچ‌کدام نیست و خوانا می‌ماند."""
    text = f"{value:,}"
    assert redact_pii(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("کارت 6037-9911-1111-1112.", "کارت ****1112."),
        ("به ۰۹۱۲۳۴۵۶۷۸۹ پیامک شد", "به ****6789 پیامک شد"),
        ("+989123456789", "****6789"),
        ("IR06 0120 0000 0000 1234 5678 90", "[REDACTED]"),
        ("کد 0013542419", "کد [REDACTED]"),
        ("کد 0013542418", "کد 0013542418"),  # رقم کنترل نادرست: شناسهٔ عادی
        ("6037991111111118", "6037991111111118"),
        ("1111111111", "1111111111"),
        ("0912 345 67 89", "****6789"),
        ("(0912) 345-6789", "(****6789"),
        ("+98 (912) 345 6789", "****6789"),
        ("6037.9911.1111.1112", "****1112"),
        ("6037 9911\u200c1111  1112", "****1112"),
        # مبلغ، نرخ، زمان و نشانی شبکه خوانا می‌مانند
        ("912345.6789", "912345.6789"),
        ("91234567.89", "91234567.89"),
        ("12345678.90123456", "12345678.90123456"),
        ("2026-12-23T20:58:54.912345Z", "2026-12-23T20:58:54.912345Z"),
        ("192.168.100.200:51234", "192.168.100.200:51234"),
    ],
)
def test_masks(text: str, expected: str) -> None:
    assert redact_pii(text) == expected


def test_check_digits() -> None:
    assert luhn_valid([4, 5, 3, 2, 0, 1, 5, 1, 1, 2, 8, 3, 0, 3, 6, 6])
    assert not luhn_valid([0] * 16)
    assert sheba_valid([int(c) for c in _sheba("0120000000001234567890")])
    assert not national_id_valid([1] * 10)
