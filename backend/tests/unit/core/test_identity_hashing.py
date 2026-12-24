"""رازهای هویت (INV-IAM-04، INV-IAM-05): شکل hash، بلیت، کد، TOTP و کد بازیابی."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from hesabketab.core.domain.identity_secrets import (
    DEVICE,
    HANDOFF,
    INVITATION,
    SESSION,
    PasswordHashes,
    ServerSecrets,
    base32_code,
    canonical_base32,
    new_api_key,
    new_token,
    otpauth_uri,
    split_api_key,
    token_matches,
    totp_code,
    totp_step,
)

NOW = datetime(2027, 3, 21, 20, 30, tzinfo=UTC)  # نیمه‌شب تهران، آغاز ۱۴۰۶
SERVER = ServerSecrets(b"r" * 32)
RFC_SECRET = b"12345678901234567890"


@pytest.mark.inv("INV-IAM-04")
def test_inv_iam_04_a_password_is_kept_as_argon2id_with_the_agreed_cost() -> None:
    hashes = PasswordHashes()
    first, second = hashes.hash("گذرواژهٔ دراز من"), hashes.hash("گذرواژهٔ دراز من")
    for stored in (first, second):
        assert re.fullmatch(r"\$argon2id\$v=19\$m=65536,t=3,p=1\$[A-Za-z0-9+/]{22}\$[A-Za-z0-9+/]{43}", stored)
        assert hashes.verify(stored, "گذرواژهٔ دراز من")
        assert not hashes.verify(stored, "گذرواژهٔ دراز من ")
        assert not hashes.needs_rehash(stored)
    assert first != second
    cheap = PasswordHashes(memory_kib=8 * 1024, time_cost=1).hash("x")
    assert hashes.verify(cheap, "x")
    assert hashes.needs_rehash(cheap)


@pytest.mark.inv("INV-IAM-04")
def test_inv_iam_04_a_broken_or_missing_hash_never_matches() -> None:
    hashes = PasswordHashes(memory_kib=1024, time_cost=1)
    for stored in (None, "", "$argon2id$disabled", "$2b$12$abcdefghijklmnopqrstuv", "plain"):
        assert not hashes.verify(stored, "plain")
        assert not hashes.verify(stored, "")
    assert not hashes.verify(hashes.hash("\ud800"), "\udfff")  # نویسهٔ ناقص خطای ۵۰۰ نمی‌شود


@pytest.mark.inv("INV-IAM-05")
def test_inv_iam_05_a_token_of_one_kind_is_not_another() -> None:
    kinds = (SESSION, DEVICE, HANDOFF, INVITATION)
    for kind in kinds:
        token = new_token(kind)
        assert [token_matches(k, token) for k in kinds] == [k == kind for k in kinds]
        for altered in (token[:-1], token + "A", f" {token}", token.replace(".", "_", 1), token.upper(), f"{token}\n"):
            assert not token_matches(kind, altered)
    assert len({new_token(SESSION) for _ in range(100)}) == 100


@given(st.dictionaries(st.sampled_from("ucih"), st.text(max_size=60), max_size=4))
def test_a_ticket_opens_only_as_itself_and_in_time(claims: dict[str, str]) -> None:
    ticket = SERVER.seal_ticket("mfa", claims, NOW)
    just_before = NOW - timedelta(milliseconds=1)
    assert SERVER.open_ticket("mfa", ticket, just_before) == {**claims, "exp": NOW.timestamp()}
    assert SERVER.open_ticket("mfa", ticket, NOW) is None  # درست در لحظهٔ پایان دیگر معتبر نیست
    assert SERVER.open_ticket("otp", ticket, just_before) is None
    assert ServerSecrets(b"s" * 32).open_ticket("mfa", ticket, just_before) is None


@given(st.integers(0, 10_000), st.integers(1, 63))
def test_a_changed_ticket_is_refused(position: int, shift: int) -> None:
    ticket = SERVER.seal_ticket("mfa", {"u": "x"}, NOW)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    position %= len(ticket) - 1  # بیت‌های بی‌استفادهٔ نویسهٔ آخر محتوا نیستند
    char = alphabet[(alphabet.index(ticket[position]) + shift) % 64]
    forged = ticket[:position] + char + ticket[position + 1 :]
    assert SERVER.open_ticket("mfa", forged, NOW - timedelta(minutes=1)) is None


def test_the_length_of_a_ticket_does_not_tell_who_it_is_for() -> None:
    unknown = SERVER.seal_ticket("otp", {"c": str(uuid4()), "h": "x"}, NOW)
    known = SERVER.seal_ticket("otp", {"c": str(uuid4()), "h": "x", "n": "1"}, NOW)
    assert len(unknown) == len(known)
    for garbage in ("", "!", "AAAA", "é" * 50, unknown[:20]):
        assert SERVER.open_ticket("otp", garbage, NOW) is None


@pytest.mark.inv("INV-IAM-14")
def test_inv_iam_14_a_code_hash_belongs_to_one_challenge_and_one_server() -> None:
    codes = {SERVER.new_otp() for _ in range(300)}
    assert all(re.fullmatch(r"[0-9]{6}", code) for code in codes)
    assert len(codes) > 290
    challenge = uuid4()
    stored = SERVER.otp_hash(challenge, "123456")
    assert stored == SERVER.otp_hash(challenge, "123456")
    assert stored != SERVER.otp_hash(uuid4(), "123456")
    assert stored != ServerSecrets(b"s" * 32).otp_hash(challenge, "123456")


# ---------------------------------------------------------------- TOTP


@pytest.mark.parametrize(
    ("seconds", "code"),
    [
        (59, "287082"),
        (1111111109, "081804"),
        (1111111111, "050471"),
        (1234567890, "005924"),
        (2000000000, "279037"),
        (20000000000, "353130"),
    ],
)
def test_totp_matches_the_published_vectors(seconds: int, code: str) -> None:
    """RFC 6238 پیوست B، شش رقم آخر ستون SHA-1."""
    assert totp_code(RFC_SECRET, seconds // 30) == code


def test_a_totp_step_is_used_once_and_only_nearby() -> None:
    step = int(NOW.timestamp()) // 30
    for offset in (-2, -1, 0, 1, 2):
        found = totp_step(RFC_SECRET, totp_code(RFC_SECRET, step + offset), NOW, after=None)
        assert found == (step + offset if abs(offset) <= 1 else None)
    code = totp_code(RFC_SECRET, step)
    assert totp_step(RFC_SECRET, code, NOW, after=step - 1) == step
    assert totp_step(RFC_SECRET, code, NOW, after=step) is None
    assert totp_step(RFC_SECRET, totp_code(RFC_SECRET, step - 1), NOW, after=step) is None  # گام کهنه‌تر
    for wrong in ("", "12345", "1234567", "۱۲۳۴۵۶", "\ud800"):
        assert totp_step(RFC_SECRET, wrong, NOW, after=None) is None


def test_the_authenticator_address_escapes_the_name() -> None:
    uri = otpauth_uri(RFC_SECRET, "علی & پسران (a:b)", "حساب‌کتاب")
    assert uri.startswith("otpauth://totp/")
    assert re.fullmatch(r"[A-Za-z0-9%._~:/?&=-]+", uri)
    assert uri.count("&") == 4
    assert "secret=GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ&" in uri


# ---------------------------------------------------------------- کد خواندنی و کلید API


@given(st.data())
def test_a_typed_code_is_read_however_it_is_typed(data: st.DataObject) -> None:
    code = base32_code(80)
    assert re.fullmatch(r"([a-z2-7]{4}-){3}[a-z2-7]{4}", code)
    typed = "".join(
        data.draw(st.sampled_from(["", " ", "-"])) + data.draw(st.sampled_from([c, c.upper()]))
        for c in code.replace("-", "")
    )
    assert canonical_base32(typed) == canonical_base32(code) == code.replace("-", "")


@pytest.mark.inv("INV-IAM-10")
def test_inv_iam_10_the_parts_of_an_api_key() -> None:
    prefix, key = new_api_key("live")
    assert re.fullmatch(r"hk_live_[a-z2-7]{16}", prefix)
    parts = split_api_key(key)
    assert parts is not None
    assert parts[0] == prefix
    assert len(parts[1]) == 52  # ۲۵۶ بیت
    for altered in (key[:-1], key + "a", key.upper(), prefix, f"{key}\n"):
        assert split_api_key(altered) is None
