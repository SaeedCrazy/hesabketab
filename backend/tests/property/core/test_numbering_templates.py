"""الگو و دورهٔ شماره در پایتون همان است که پایگاه داده می‌پذیرد و می‌سازد (INV-NUM-04، INV-NUM-08)."""

from __future__ import annotations

import re
from datetime import date
from uuid import uuid4

import psycopg
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from tests.support.database import Database
from tests.support.numbering import INVOICE, add_device
from tests.support.tenants import SeedTenant

from hesabketab.core.domain.numbering import (
    PREFIX_PATTERN,
    Codes,
    ResetPolicy,
    SeriesScope,
    bake_pattern,
    formatted_matches,
    issued_text_regex,
    pattern_problem,
    period_key,
    period_matches,
    render_number,
    render_template,
    tokens_of,
)

pytestmark = pytest.mark.db
SHARED = settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
PIECE = st.sampled_from(
    ["{seq}", "{seq:4}", "{seq:12}", "{seq:0}", "{prefix}", "{company}", "{branch}", "{device}", "{fy}", "{jy}",
     "{jy2}", "{jm}", "{gy}", "{", "}", "{x}", "-", "/", "K1", "فروش", "۱۴", " ", "7"]
)  # fmt: skip
PATTERN = st.lists(PIECE, max_size=7).map("".join)
DAY = st.dates(date(1990, 1, 1), date(2080, 12, 31))
CODES = Codes("INV", "MAIN", "B1")


@given(templates=st.lists(PATTERN, min_size=1, max_size=20), value=st.integers(1, 10**15))
@example(templates=["{seq}", "a{seq:4}b", "{seq}{seq}", "{jy}{seq}", ""], value=12345)
@SHARED
def test_sql_and_python_render_the_same_number(db: Database, templates: list[str], value: int) -> None:
    with db.connect() as conn:
        for template in templates:
            try:
                expected: str | None = render_number(template, value)
            except ValueError:
                expected = None
            try:
                with conn.transaction():
                    row = conn.execute("SELECT core.number_render(%s, %s)", (template, value)).fetchone()
            except psycopg.errors.RaiseException as exc:
                row = (None,) if "HK_NUM_BAD_TEMPLATE" in str(exc) else (str(exc),)
            assert row == (expected,), template


KEY = st.one_of(
    st.sampled_from(["all", "jy:1405", "jm:1405-01", "jm:1405-13", "jy:14055", "fy:x", "", "jy:۱۴۰۵"]),
    st.uuids().map(lambda u: f"fy:{u}"),
    st.from_regex(re.compile(r"(jy|jm|fy|all):?[0-9-]{0,8}", re.ASCII), fullmatch=True),
)


@pytest.mark.inv("INV-NUM-04")
@given(keys=st.lists(KEY, min_size=1, max_size=20))
@SHARED
def test_sql_and_python_agree_on_the_period_of_a_policy(db: Database, keys: list[str]) -> None:
    pairs = [(policy, key) for policy in ResetPolicy for key in keys]
    with db.connect() as conn:
        for policy, key in pairs:
            row = conn.execute("SELECT core.number_period_matches(%s, %s)", (policy.value, key)).fetchone()
            assert row == (period_matches(policy, key),), (policy, key)


@pytest.mark.inv("INV-NUM-04")
@given(day=DAY, policy=st.sampled_from(list(ResetPolicy)))
@SHARED
def test_every_key_of_every_day_fits_its_policy_and_no_other(db: Database, day: date, policy: ResetPolicy) -> None:
    key = period_key(policy, day, uuid4())
    with db.connect() as conn:
        for other in ResetPolicy:
            assert conn.execute("SELECT core.number_period_matches(%s, %s)", (other.value, key)).fetchone() == (
                other is policy,
            )


@pytest.mark.inv("INV-NUM-04", "INV-NUM-08")
@given(patterns=st.lists(PATTERN, min_size=1, max_size=12), scope=st.sampled_from(list(SeriesScope)))
@example(patterns=["K1-{seq}", "{seq}", "{jy}-{seq}", "{device}-{seq}", "K{seq}"], scope=SeriesScope.DEVICE)
@SHARED
def test_every_pattern_the_service_accepts_is_accepted_by_the_table(
    db: Database, tenant_a: SeedTenant, patterns: list[str], scope: SeriesScope
) -> None:
    """سرویس سخت‌گیرتر است (توکن بی مقدار، طول شمارهٔ کامل)، هرگز آسان‌گیرتر."""
    device = add_device(db, tenant_a) if scope is SeriesScope.DEVICE else None
    branch = tenant_a.branch_id if scope is not SeriesScope.COMPANY else None
    codes = CODES if branch else Codes("INV", "MAIN")
    insert = (
        "INSERT INTO core.number_series (tenant_id, company_id, code, name, doc_type, scope, branch_id, device_id,"
        " allocation, pattern, prefix, reset_policy, is_default)"
        " VALUES (%s, %s, %s, 'x', %s, %s, %s, %s, %s, %s, 'INV', 'never', false)"
    )
    allocation = "device" if device else "server"
    with db.admin() as conn:
        for pattern in dict.fromkeys(patterns):
            try:
                with conn.transaction(force_rollback=True):
                    place = (scope.value, branch, device, allocation, pattern)
                    conn.execute(insert, (tenant_a.id, tenant_a.company_id, uuid4().hex, INVOICE, *place))
                    stored = True
            except psycopg.errors.CheckViolation:
                stored = False
            assert stored or pattern_problem(pattern, scope, codes), pattern


@given(pattern=PATTERN, day=DAY, value=st.integers(1, 10**15 - 1), fiscal=st.from_regex(r"\A[0-9A-Za-z._-]{1,20}\Z"))
def test_an_accepted_pattern_always_makes_a_storable_number(pattern: str, day: date, value: int, fiscal: str) -> None:
    """پذیرفته یعنی هیچ سندی هنگام ثبت از الگو خطا نمی‌گیرد، و متن ساخته‌شده همان شماره شناخته می‌شود."""
    if pattern_problem(pattern, SeriesScope.BRANCH, CODES):
        return
    template = render_template(pattern, CODES, day, fiscal)
    formatted = render_number(template, value)
    assert 1 <= len(formatted) <= 100
    assert not re.search(r"[{}]", formatted)
    key = period_key(ResetPolicy.JALALI_MONTH, day)
    assert formatted_matches(pattern, CODES, key, value, formatted)
    if "7" not in pattern and not tokens_of(pattern):
        assert not formatted_matches(pattern, CODES, key, value + 1, formatted)


@pytest.mark.inv("INV-NUM-02")
@given(pattern=PATTERN, day=DAY, value=st.integers(1, 10**15 - 1), fiscal=st.from_regex(r"\A[0-9A-Za-z._-]{1,20}\Z"))
@example(pattern="{fy}{seq}", day=date(2026, 3, 21), value=12, fiscal="1405")
@example(pattern="{seq}{fy}", day=date(2026, 3, 21), value=12, fiscal="1405")
@SHARED
def test_every_number_a_pattern_prints_is_found_by_its_search(
    db: Database, pattern: str, day: date, value: int, fiscal: str
) -> None:
    """`reissued` با همین عبارت دنبال شمارهٔ تکراری می‌گردد: هیچ متنی جا نمی‌ماند و عدد کم‌تر از خودش خوانده نمی‌شود."""
    if pattern_problem(pattern, SeriesScope.BRANCH, CODES):
        return
    formatted = render_number(render_template(pattern, CODES, day, fiscal), value)
    with db.connect() as conn:
        call = "SELECT substring(%s::text FROM %s::text)::numeric >= %s"
        found = conn.execute(call, (formatted, issued_text_regex(pattern, CODES), value)).fetchone()
    assert found == (True,)


PREFIX_CHARS = st.sampled_from(
    "A9-/.{}~! \u200b\u202e\u06f1\u0663\u200c\n\x07\u061c\u0640آکيیةءۀ\u0670\u06d4"
) | st.characters(exclude_categories=["Cs"], exclude_characters="\x00")


@pytest.mark.inv("INV-NUM-08")
@given(prefixes=st.lists(st.text(PREFIX_CHARS, max_size=22), min_size=1, max_size=20))
@SHARED
def test_sql_and_python_accept_the_same_prefixes(db: Database, tenant_a: SeedTenant, prefixes: list[str]) -> None:
    insert = (
        "INSERT INTO core.number_series (tenant_id, company_id, code, name, doc_type, scope, pattern, prefix,"
        " reset_policy, is_default)"
        " VALUES (%s, %s, %s, 'x', 'test.note', 'company', '{prefix}{seq}', %s, 'never', false)"
    )
    with db.admin() as conn:
        for prefix in prefixes:
            accepted = re.fullmatch(PREFIX_PATTERN, prefix) is not None
            try:
                with conn.transaction(force_rollback=True):
                    conn.execute(insert, (tenant_a.id, tenant_a.company_id, uuid4().hex, prefix))
                    stored = True
            except psycopg.errors.CheckViolation:
                stored = False
            assert stored == accepted, ascii(prefix)
            assert not accepted or prefix.isprintable()


@pytest.mark.inv("INV-NUM-08")
@given(
    pattern=st.sampled_from(
        ["{device}-{jy}-{seq}", "{prefix}{device}/{seq:4}", "{branch}{device}-{seq}", "{device}.{seq:2}"]
    ),
    first=st.from_regex(r"\A[A-Z][0-9]{1,2}\Z"),
    second=st.from_regex(r"\A[A-Z][0-9]{1,2}\Z"),
    day=DAY,
    values=st.tuples(st.integers(1, 3000), st.integers(1, 3000)),
)
def test_two_devices_never_print_one_number(
    pattern: str, first: str, second: str, day: date, values: tuple[int, int]
) -> None:
    baked = [bake_pattern(pattern, CODES, code) for code in (first, second)]
    assert not any(pattern_problem(p, SeriesScope.DEVICE, CODES) for p in baked)
    printed = [render_number(render_template(p, CODES, day, "1405"), v) for p, v in zip(baked, values, strict=True)]
    assert (printed[0] == printed[1]) == ((first, values[0]) == (second, values[1]))
