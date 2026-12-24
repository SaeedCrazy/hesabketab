"""قاعده‌های اعلان بی پایگاه داده (۰۲ §۵.۱۳): متن، انتخاب کانال، شمار بخش پیامک و سقف اعتبار."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from hesabketab.core.domain.messages import CATALOGUE, Phrase
from hesabketab.core.domain.notifications import (
    Channel,
    DisplayUnit,
    SmsCredit,
    SmsPartLimits,
    TemplateFaultError,
    channels_for,
    check_template,
    render,
    sms_parts,
    stored_param,
)
from hesabketab.kernel.money import Money

LIMITS = SmsPartLimits()
FA, EN = "fa-IR", "en-US"
IN_APP, SMS, EMAIL = Channel.IN_APP, Channel.SMS, Channel.EMAIL
channels = st.sampled_from(list(Channel))


@pytest.mark.parametrize(
    ("value", "locale", "shown"),
    [
        (Money(Decimal(1250000), "IRR"), FA, "۱٬۲۵۰٬۰۰۰ ریال"),
        (Money(Decimal(1250005), "IRR"), EN, "1,250,005 IRR"),
        (Money(Decimal("12.50"), "USD"), FA, "۱۲٫۵ USD"),
        (Decimal("0.125"), FA, "۰٫۱۲۵"),
        (12000, EN, "12,000"),
        ("۰۰۷", FA, "۰۰۷"),
        ("فاکتور 1405", FA, "فاکتور ۱۴۰۵"),
        ("INV-1405", FA, "INV-1405"),
        ("https://a.example/t/12", FA, "https://a.example/t/12"),
        (date(2025, 3, 20), FA, "۱۴۰۳/۱۲/۳۰"),  # سال کبیسه
        (date(2025, 3, 20), EN, "2025-03-20"),
        (datetime(2026, 3, 20, 20, 29, tzinfo=UTC), FA, "۱۴۰۴/۱۲/۲۹ ۲۳:۵۹"),
        (datetime(2026, 3, 20, 20, 30, tzinfo=UTC), FA, "۱۴۰۵/۰۱/۰۱ ۰۰:۰۰"),  # نیمه‌شب تهران
        ("2026-03-20 20:30:00.5+00", FA, "۱۴۰۵/۰۱/۰۱ ۰۰:۰۰"),  # همان‌طور که تریگر پایگاه داده می‌نویسد
        ("2026-13-45T10:00:00Z", FA, "2026-13-45T10:00:00Z"),  # فقط شبیه تاریخ است
        ("2026-13-45 10:00:00+00", FA, "۲۰۲۶-۱۳-۴۵ ۱۰:۰۰:۰۰+۰۰"),
        ("9999-12-31T23:59:59Z", EN, "9999-12-31T23:59:59Z"),
        (Phrase("core.client.web"), FA, "مرورگر"),
        (Phrase("core.client.web"), EN, "a browser"),
    ],
)
def test_a_value_is_shown_for_its_reader(value: object, locale: str, shown: str) -> None:
    assert render("{x}", {"x": value}, {"x"}, locale=locale) == shown  # type: ignore[dict-item]


DATE_LIKE = st.from_regex(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(Z|[+-][0-9]{2}(:?[0-9]{2})?)\Z")


@given(st.text() | DATE_LIKE, st.sampled_from([FA, EN]))
def test_no_text_of_a_user_breaks_a_notice(value: str, locale: str) -> None:
    """عنوان فاکتور یا نام مشتری هر چه باشد فرمانِ صاحب خبر برنمی‌گردد."""
    assert isinstance(render("{x}", {"x": value}, {"x"}, locale=locale), str)


def test_every_message_has_both_languages() -> None:
    for code, text in CATALOGUE.items():
        assert set(text) == {FA, EN}, code
        assert re.search(r"[آ-ی]", text["fa-IR"]), code
        assert not re.search(r"[آ-ی]", text["en-US"]), code
        assert set(re.findall(r"\{\w+\}", text["fa-IR"])) == set(re.findall(r"\{\w+\}", text["en-US"])), code
    with pytest.raises(LookupError):
        Phrase("core.client.absent")


def test_an_amount_follows_the_display_unit() -> None:
    amount = Money(Decimal(1250005), "IRR")
    assert render("{x}", {"x": amount}, {"x"}, locale=FA, unit=DisplayUnit.IRT) == "۱۲۵٬۰۰۰٫۵ تومان"
    assert stored_param(amount) == "1250005 IRR"  # ذخیره همیشه به ریال است


def test_a_value_is_never_read_as_a_template() -> None:
    params = {"name": "{secret}", "secret": "x"}
    assert render("سلام {name}", params, {"name", "secret"}, locale=FA) == "سلام {secret}"


@pytest.mark.parametrize("text", ["{other}", "{ name }", "{name", "name}", "{{name}}", "{name.__class__}", "{0}", "{}"])
def test_a_template_with_anything_but_its_variables_is_refused(text: str) -> None:
    with pytest.raises(TemplateFaultError):
        check_template(text, {"name"})
    check_template("سلام {name}، {name}", {"name"})


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        ("ا" * 70, 1),
        ("ا" * 71, 2),
        ("ا" * 134, 2),
        ("ا" * 135, 3),
        ("a" * 160, 1),
        ("a" * 161, 2),
        ("a" * 159 + "€", 3),  # یک نویسهٔ بیرون از ASCII همهٔ پیام را UCS-2 می‌کند
        ("[" * 80, 1),
        ("[" * 81, 2),
        ("\N{GRINNING FACE}" * 35, 1),
        ("\N{GRINNING FACE}" * 36, 2),
        ("", 1),
    ],
)
def test_sms_parts(text: str, parts: int) -> None:
    assert sms_parts(text, LIMITS) == parts


@given(st.text(max_size=400), st.text(max_size=5))
def test_a_longer_text_never_has_fewer_parts(text: str, more: str) -> None:
    assert 1 <= sms_parts(text, LIMITS) <= sms_parts(text + more, LIMITS)


def test_a_provider_may_count_differently() -> None:
    assert sms_parts("ا" * 70, SmsPartLimits(single=65, multi=60)) == 2


@pytest.mark.inv("INV-NTF-01")
@given(st.sets(channels), st.sets(channels), st.dictionaries(channels, st.booleans()), st.booleans())
def test_the_default_channels_of_a_mandatory_category_stay_on(
    offered: set[Channel], default: set[Channel], chosen: dict[Channel, bool], mandatory: bool
) -> None:
    picked = set(channels_for(offered=offered, default=default, mandatory=mandatory, chosen=chosen))
    assert picked <= offered
    if mandatory:
        assert offered & default <= picked
    for channel in offered - (default if mandatory else set()):
        assert (channel in picked) == chosen.get(channel, channel in default)


def test_the_caller_only_narrows_the_channels() -> None:
    both = {"offered": {IN_APP, SMS}, "default": {IN_APP}, "mandatory": False, "chosen": {}}
    assert channels_for(**both, asked={SMS}) == ()  # type: ignore[arg-type]
    assert channels_for(**both | {"chosen": {SMS: True}}, asked={SMS}) == (SMS,)  # type: ignore[arg-type]
    assert channels_for(**both | {"chosen": {SMS: True}}) == (IN_APP, SMS)  # type: ignore[arg-type]


@pytest.mark.inv("INV-NTF-03")
@pytest.mark.parametrize(
    ("cap", "used", "parts", "allowed"),
    [
        (10, 9, 1, True),
        (10, 9, 2, False),
        (10, 10, 1, False),
        (0, 0, 1, False),
        (None, 10**9, 5, True),
        (5, 9, 1, False),
    ],
)
def test_the_cap_is_never_passed(cap: int | None, used: int, parts: int, allowed: bool) -> None:
    assert SmsCredit(cap, used).allows(parts) is allowed


@pytest.mark.parametrize(
    ("used", "threshold"), [(0, None), (79, None), (80, 80), (94, 80), (95, 95), (100, 95), (130, 95)]
)
def test_the_highest_passed_threshold_warns(used: int, threshold: int | None) -> None:
    assert SmsCredit(100, used).warning(80) == threshold
    assert SmsCredit(None, used).warning(80) is None
    assert SmsCredit(0, 0).warning(80) == 95
