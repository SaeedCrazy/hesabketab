"""قاعده‌های خالص هویت: قفل، عامل دوم، رمز، PIN و کلید دستگاه."""

from __future__ import annotations

import base64
from datetime import timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from hesabketab.core.domain.identity_device import decode_base64url, is_device_key, is_signed
from hesabketab.core.domain.identity_login import mask_login
from hesabketab.core.domain.identity_policy import (
    PasswordProblem,
    clean_password,
    lock_after,
    password_problem,
    pin_is_weak,
    pin_needs_full_login,
    second_factors,
    step_up_factors,
)


def test_the_lock_grows_and_stops_at_an_hour() -> None:
    minutes = [None if (lock := lock_after(n)) is None else lock // timedelta(minutes=1) for n in range(1, 14)]
    assert minutes == [None, None, None, None, 1, 2, 4, 8, 16, 32, 60, 60, 60]
    assert lock_after(10**9) == timedelta(hours=1)


def test_two_rounds_of_wrong_pins_need_a_full_login() -> None:
    assert [pin_needs_full_login(n, 5) for n in (0, 5, 9, 10, 50)] == [False, False, False, True, True]


@pytest.mark.parametrize(
    ("amr", "have", "expected"),
    [
        (["pwd"], {"totp", "recovery", "phone"}, ["totp", "recovery"]),
        (["pwd"], {"totp", "phone"}, ["totp"]),
        (["pwd"], {"phone"}, ["otp_sms"]),
        (["pwd"], set(), []),
        (["otp_sms"], {"phone", "password"}, ["password"]),
        (["otp_sms"], {"phone"}, []),
        (["otp_sms"], {"totp", "password"}, ["totp"]),
    ],
)
def test_the_second_factor_is_never_the_first_one_again(amr: list[str], have: set[str], expected: list[str]) -> None:
    owned = {name: name in have for name in ("totp", "recovery", "password", "phone")}
    assert second_factors(amr, **owned) == expected


def test_a_step_up_repeats_the_second_factor() -> None:
    owned = {"totp": False, "recovery": False, "password": True, "phone": True}
    assert step_up_factors(["pwd", "otp_sms"], **owned) == ["otp_sms"]
    assert step_up_factors(["otp_sms"], **owned) == ["password"]
    assert step_up_factors(["pwd", "totp"], **{**owned, "totp": True}) == ["totp"]


WEAK = {
    "123456789": PasswordProblem.TOO_SHORT,
    "": PasswordProblem.TOO_SHORT,
    "P@ssw0rd1404": PasswordProblem.COMMON,
    "Password123!": PasswordProblem.COMMON,
    "qwertyuiop": PasswordProblem.COMMON,
    "1234567890": PasswordProblem.COMMON,
    "aaaaaaaaaaaa": PasswordProblem.COMMON,
    "abc1abc1abc1": PasswordProblem.COMMON,
    "1qaz2wsx3edc": PasswordProblem.COMMON,
    "رمزعبور۱۲۳۴": PasswordProblem.COMMON,
    "tehran@tehran": PasswordProblem.COMMON,
    "09121234567a": PasswordProblem.PERSONAL,
    "Ali.Rezaei1": PasswordProblem.PERSONAL,
    "ali.rezaei@example.test": PasswordProblem.PERSONAL,
    "\ufdfa": PasswordProblem.TOO_SHORT,  # یک نویسه که NFKC آن هجده حرف است
    "e\u0301" * 5: PasswordProblem.TOO_SHORT,  # ده نویسه که NFKC آن پنج حرف است
}


@pytest.mark.parametrize("password", WEAK)
def test_guessable_passwords_are_refused(password: str) -> None:
    personal = ("09121234567", "ali.rezaei@example.test")
    assert password_problem(password, min_length=10, personal=personal) is WEAK[password]


@pytest.mark.parametrize(
    "password", ["Qaleh-Rudkhan 7719", "correct horse battery", "نان و پنیر و سبزی", "8302957164", "kX9#mQ2$vL"]
)
def test_a_password_needs_length_not_symbols(password: str) -> None:
    assert password_problem(password, min_length=10, personal=("09121234567",)) is None


def test_the_same_password_from_another_keyboard_is_the_same() -> None:
    assert clean_password("ｐａｓｓ１２") == clean_password("pass12")


@pytest.mark.parametrize("pin", ["0000", "1111", "1234", "4321", "2345", "9876", "1212", "6969", "1122", "112233"])
def test_guessable_pins_are_refused(pin: str) -> None:
    assert pin_is_weak(pin)


@pytest.mark.parametrize("pin", ["4826", "5937", "90417", "38205716", "4488"])
def test_an_ordinary_pin_is_accepted(pin: str) -> None:
    assert not pin_is_weak(pin)


def test_masked_contact_shows_only_the_end() -> None:
    assert mask_login("phone", "09120004567") == "****4567"
    assert mask_login("email", "someone@example.test") == "s***@example.test"
    assert mask_login("username", "someone") == "s***"


@given(st.binary(max_size=100), st.sampled_from(["ed25519", "ecdsa_p256", "rsa"]))
def test_random_bytes_are_never_a_valid_signature(noise: bytes, alg: str) -> None:
    assert not is_signed(alg, noise, b"message", noise)
    if alg == "rsa" or len(noise) not in {32, 33, 65}:
        assert not is_device_key(alg, noise)


@given(st.binary(max_size=80))
def test_base64url_is_read_with_or_without_padding(raw: bytes) -> None:
    text = base64.urlsafe_b64encode(raw).decode()
    assert decode_base64url(text) == raw
    assert decode_base64url(text.rstrip("=")) == raw
    assert decode_base64url(f"{text}!") is None
