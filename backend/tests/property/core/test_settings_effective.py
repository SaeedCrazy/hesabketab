"""مقدار مؤثر و درستی مقدار: پایتون همان است که پایگاه داده می‌گوید (INV-SET-01، INV-SET-03)."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from tests.support.database import Database
from tests.support.settings import define, definition, entitle, scoped, store
from tests.support.tenants import SeedTenant, add_member

from hesabketab.core.domain.settings import (
    Level,
    SettingScope,
    Source,
    StoredSetting,
    effective,
    value_problems,
)
from hesabketab.kernel.ids import uuid7

pytestmark = pytest.mark.db
SHARED = settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
KEY, CAPPED = "test.effective", "test.capped"
CHOICES = st.dictionaries(
    st.sampled_from(["tenant", "company", "other", "branch", "far", "user", "peer"]), st.integers(0, 9)
)


@pytest.mark.inv("INV-SET-03")
@given(chosen=CHOICES, cap=st.one_of(st.none(), st.integers(0, 9)), enabled=st.booleans())
@example(chosen={"tenant": 9}, cap=3, enabled=True)
@example(chosen={}, cap=3, enabled=True)
@SHARED
def test_sql_and_python_find_the_same_effective_value(
    db: Database, tenant_a: SeedTenant, chosen: dict[str, int], cap: int | None, enabled: bool
) -> None:
    """هر ترکیب مقدارهای گذاشته‌شده، برای هر پرسنده؛ با سقف و بی سقف."""
    company, branch, user = tenant_a.company_id, tenant_a.branch_id, tenant_a.owner.user_id
    other, far, peer = uuid7(), uuid7(), uuid7()
    places = {
        "tenant": SettingScope(Level.TENANT),
        "company": SettingScope(Level.COMPANY, company),
        "branch": SettingScope(Level.BRANCH, company, branch),
        "user": SettingScope(Level.USER, user_id=user),
    }
    stored = {name: value for name, value in chosen.items() if name in places}
    for key, cap_key in ((KEY, None), (CAPPED, CAPPED)):
        define(db, "int", 5, key=key, platform_cap_key=cap_key)
    with scoped(db, tenant_a.id) as conn:
        for key in (KEY, CAPPED):
            for name, value in stored.items():
                store(conn, tenant_a.id, key, places[name], value)
        if cap is not None:
            entitle(conn, tenant_a.id, CAPPED, cap, enabled=enabled)
        for key, limit in ((KEY, None), (CAPPED, cap if enabled else None)):
            spec = definition("int", key=key, default_value=5, platform_cap_key=None if key == KEY else CAPPED)
            values = [StoredSetting(uuid7(), key, places[name], value, 1) for name, value in stored.items()]
            for c in (None, company, other):
                for b in (None, branch, far):
                    for u in (None, user, peer):
                        found = effective(spec, values, cap=limit, company_id=c, branch_id=b, user_id=u)
                        row = conn.execute(
                            "SELECT core.setting_effective(%s, %s, %s, %s) AS v", (key, c, b, u)
                        ).fetchone()
                        assert row == {"v": found.value}, (key, c, b, u)
                        assert limit is None or found.value <= limit
                        if found.source not in {Source.DEFAULT, Source.PLATFORM}:
                            assert stored[found.source.value] == found.value
        conn.rollback()


@pytest.mark.inv("INV-SET-03")
def test_a_personal_choice_belongs_to_one_person(db: Database, tenant_a: SeedTenant) -> None:
    peer = add_member(db, tenant_a, "peer")
    define(db, "int", 5, key=KEY)
    with scoped(db, tenant_a.id) as conn:
        for member, value in ((tenant_a.owner, 1), (peer, 2)):
            store(conn, tenant_a.id, KEY, SettingScope(Level.USER, user_id=member.user_id), value)
        for member, value in ((tenant_a.owner, 1), (peer, 2)):
            row = conn.execute(
                "SELECT core.setting_effective(%s, NULL, NULL, %s) AS v", (KEY, member.user_id)
            ).fetchone()
            assert row == {"v": value}
        conn.rollback()


TEXT = st.text(st.characters(codec="utf-8", exclude_characters="\x00"), max_size=12)
VALUES = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(-(10**20), 10**20),
        st.floats(-1e15, 1e15, allow_nan=False),
        TEXT,
        st.sampled_from(["12.50", "۱۲", "-0", "+1", "1.", "1e3", "2024-02-29", "2023-02-29", "0000-01-01",
                         "2024-2-9", "secret://pay/key", "secret://Pay", "secret://", "fa", "en", "2024-02-29\n", "1\n",
                         "10000-01-01"]),
        st.dates().map(str),
        st.decimals(allow_nan=False, allow_infinity=False, places=3).map(str),
    ),
    lambda inner: st.one_of(st.lists(inner, max_size=3), st.dictionaries(TEXT, inner, max_size=3)),
    max_leaves=4,
)  # fmt: skip
BOUND = st.one_of(st.none(), st.integers(-1000, 1000), st.decimals(-10, 10, places=2))


@pytest.mark.inv("INV-SET-01")
@given(
    values=st.lists(VALUES, min_size=1, max_size=12),
    kind=st.sampled_from(["bool", "int", "decimal", "text", "enum", "date", "duration_s", "secret_ref"]),
    low=BOUND,
    high=BOUND,
    max_length=st.one_of(st.none(), st.integers(1, 6)),
)
@SHARED
def test_settings_db_matches_python(
    db: Database, values: list[Any], kind: str, low: Any, high: Any, max_length: int | None
) -> None:
    """سنجش پایتون (خطای روشن) و تریگر پایگاه داده یک چیز را می‌پذیرند؛ وگرنه کاربر خطای بی‌جا یا ۵۰۰ می‌دید."""
    spec = definition(
        kind,
        enum_values=("fa", "en") if kind == "enum" else None,
        min_value=None if low is None else Decimal(low),
        max_value=None if high is None else Decimal(high),
        max_length=max_length,
    )
    row = {
        "value_type": kind,
        "enum_values": list(spec.enum_values) if spec.enum_values else None,
        "min_value": str(low) if low is not None else None,
        "max_value": str(high) if high is not None else None,
        "max_length": max_length,
    }
    check = "SELECT core.setting_value_valid(jsonb_populate_record(NULL::core.setting_def, %s::jsonb), %s::jsonb)"
    with db.connect() as conn:
        for value in values:
            stored = conn.execute(check, (json.dumps(row), json.dumps(value))).fetchone()
            assert stored == (value_problems(spec, value) == [],), (kind, value)


EDGES: list[tuple[str, dict[str, Any], list[Any], list[Any]]] = [  # نوع، محدوده، پذیرفته، ردشده
    ("bool", {}, [True, False], [1, "true"]),
    ("int", {"min_value": 100, "max_value": 1000}, [100, 101, 999, 1000], [99, 1001, 10**12, "500", 500.5, True]),
    ("int", {"max_value": 5}, [-(10**12), 5], [6]),
    ("duration_s", {"max_value": 86_400}, [0, 86_400], [-1, 86_401]),
    ("decimal", {"min_value": "-1.5", "max_value": "2.25"}, ["-1.5", "-1.50", "0", "2.25"],
     ["-1.51", "2.250000000001", "3", "1e0", "۱", 1]),
    ("text", {"max_length": 3}, ["", "abc"], ["abcd", 1]),
    ("text", {}, ["x" * 1000], ["x" * 1001]),
    ("enum", {"enum_values": ["fa", "en"]}, ["fa"], ["de", "FA", ["fa"]]),
    ("date", {}, ["2024-02-29", "2026-03-21"],
     ["2023-02-29", "2026-02-30", "2026-13-01", "2026-04-31", "0000-01-01", "2026-3-21", "today", 20260321]),
    ("secret_ref", {}, ["secret://sms/key-1"], ["sms/key-1", "secret://SMS", "secret://" + "a" * 201]),
]  # fmt: skip


@pytest.mark.inv("INV-SET-01")
@pytest.mark.parametrize(
    ("kind", "limits", "accepted", "refused"), EDGES, ids=[f"{k}-{n}" for n, (k, *_) in enumerate(EDGES)]
)
def test_the_edges_of_every_setting_type_are_refused_by_the_table_itself(
    db: Database, tenant_a: SeedTenant, kind: str, limits: dict[str, Any], accepted: list[Any], refused: list[Any]
) -> None:
    """بی سرویس، با نوشتن مستقیم در جدول؛ و پایتون همان را می‌گوید."""
    in_python = limits | {n: Decimal(limits[n]) for n in ("min_value", "max_value") if n in limits}
    if "enum_values" in limits:
        in_python["enum_values"] = tuple(limits["enum_values"])
    spec = definition(kind, **in_python)
    key = define(db, kind, accepted[0], **limits)
    with scoped(db, tenant_a.id) as conn:
        for value, expected in [(v, True) for v in accepted] + [(v, False) for v in refused]:
            assert (value_problems(spec, value) == []) is expected, value
            if expected:
                with conn.transaction(force_rollback=True):
                    store(conn, tenant_a.id, key, SettingScope(Level.TENANT), value)
                continue
            with pytest.raises(psycopg.errors.RaiseException, match="HK_SETTING_TYPE"), conn.transaction():
                store(conn, tenant_a.id, key, SettingScope(Level.TENANT), value)
        conn.rollback()
