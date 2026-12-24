"""شناسهٔ ورود: هر نوشتار یک شکل دارد، پایگاه داده همان شکل را می‌پذیرد و شکل تأییدشده یکتاست (INV-IAM-03)."""

from __future__ import annotations

import psycopg
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from psycopg import errors
from tests.support.database import Database
from tests.support.identity import person
from tests.support.tenants import SeedTenant

from hesabketab.core.domain.identity_login import normalize_code, normalize_phone, parse_login
from hesabketab.kernel.ids import uuid7

pytestmark = pytest.mark.inv("INV-IAM-03")

SETS = {"latin": "0123456789", "persian": "۰۱۲۳۴۵۶۷۸۹", "arabic": "٠١٢٣٤٥٦٧٨٩"}
NOISE = ["", " ", "-", "(", ")", ".", "\u200c", "\u200e", "\u202b", "\u00a0", "\t"]
rests = st.text("0123456789", min_size=9, max_size=9)


@st.composite
def written(draw: st.DrawFn, rest: str) -> str:
    """یک شماره آن‌طور که آدم‌ها می‌نویسند: پیش‌شماره، رقم هر خط و جداکننده در هر جا."""
    text = draw(st.sampled_from(["09", "9", "+989", "00989", "989", "+9809", "009809", "9809"])) + rest
    return "".join(
        draw(st.sampled_from(NOISE))
        + (SETS[draw(st.sampled_from(sorted(SETS)))][int(char)] if char.isdigit() else char)
        for char in text
    )


@given(data=st.data(), rest=rests)
def test_inv_iam_03_every_way_of_writing_a_number_is_one_identifier(data: st.DataObject, rest: str) -> None:
    text = data.draw(written(rest))
    assert normalize_phone(text) == f"09{rest}"
    login = parse_login(text)
    assert login is not None
    assert (login.kind, login.value) == ("phone", f"09{rest}")


@pytest.mark.parametrize("rest", ["812345678", "898989898", "800000000", "898123456", "009898980"])
def test_inv_iam_03_a_number_that_looks_like_the_country_code_keeps_its_digits(rest: str) -> None:
    """`9812345678` همان `09812345678` است: ۹۸ اول آن کد کشور نیست."""
    for before in ("09", "9", "+989", "00989", "989", "+9809", "009809", "9809"):
        assert normalize_phone(f"{before}{rest}") == f"09{rest}", before


@pytest.mark.parametrize("text", ["98123456789", "981234567", "98", "+98", "0098", "9809812345678 1", "989812345"])
def test_inv_iam_03_a_number_with_a_missing_or_extra_digit_is_not_guessed(text: str) -> None:
    assert normalize_phone(text) is None


@given(st.text(max_size=80))
@example("9812345678")
@example("09۱۲۳۴۵۶۷۸۹")
@example("0912345678")
@example("+98 21 2345 6789")
@example("A@B.IR")
@example("\ud800")
def test_inv_iam_03_normalising_twice_changes_nothing(text: str) -> None:
    login = parse_login(text)
    if login is not None:
        assert parse_login(login.value) == login
        assert login.value.isascii() or login.kind == "email"


@given(st.integers(0, 999_999), st.data())
def test_a_code_reads_the_same_in_every_script(number: int, data: st.DataObject) -> None:
    code = f"{number:06d}"
    digits = SETS[data.draw(st.sampled_from(sorted(SETS)))]
    shown = data.draw(st.sampled_from(NOISE)).join(digits[int(char)] for char in code)
    assert normalize_code(shown) == code


emails = st.builds(
    lambda name, host, zone: f"{name}@{host}.{zone}",
    st.text("abcXYZ019._+-یک", min_size=1, max_size=20),
    st.text("abcXYZ019-", min_size=1, max_size=10),
    st.sampled_from(["example", "TEST", "invalid"]),
)
usernames = st.text("abcXYZ019._-", min_size=1, max_size=70)


@pytest.mark.db
@given(text=st.one_of(emails, usernames, rests.map(lambda r: f"+98 9{r}"), st.text(max_size=40)))
@settings(suppress_health_check=[HealthCheck.function_scoped_fixture])
def test_inv_iam_03_the_database_accepts_exactly_the_normal_form(db: Database, tenant_a: SeedTenant, text: str) -> None:
    """آنچه `parse_login` می‌پذیرد از CHECK ستون می‌گذرد؛ وگرنه کاربری که ثبت شده با همان نوشته وارد نمی‌شد."""
    login = parse_login(text)
    if login is None:
        return
    with db.admin() as conn, conn.transaction(force_rollback=True):
        conn.execute(
            "INSERT INTO core.user_login_identifier (user_id, kind, value) VALUES (%s, %s, %s)",
            (tenant_a.owner.user_id, login.kind, login.value),
        )


@pytest.mark.db
def test_inv_iam_03_one_verified_number_has_one_user(db: Database, tenant_a: SeedTenant) -> None:
    first, second = person(db, tenant_a), person(db, tenant_a)
    insert = (
        "INSERT INTO core.user_login_identifier (id, user_id, kind, value, verified_at)"
        " VALUES (%s, %s, 'phone', %s, {})"
    )
    with db.admin() as conn:  # ادعای بی تأیید شمارهٔ دیگری چیزی را نمی‌گیرد
        conn.execute(insert.format("NULL").encode(), (uuid7(), second.user_id, first.phone))
    with pytest.raises(errors.UniqueViolation), db.admin() as conn:
        conn.execute(insert.format("now()").encode(), (uuid7(), second.user_id, first.phone))
    for shape in (f"+98{first.phone[1:]}", first.phone[1:], f"{first.phone} "):
        with pytest.raises((errors.CheckViolation, psycopg.errors.RaiseException)), db.admin() as conn:
            conn.execute(insert.format("NULL").encode(), (uuid7(), second.user_id, shape))
