"""ارزیاب پایتونی برابر توابع پایگاه داده است: هر روز، هر دامنه، با جایگزین و بی آن (INV-RUL-09، INV-RUL-19)."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, timedelta
from itertools import pairwise
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from psycopg.rows import dict_row
from tests.support.database import Database
from tests.support.rules import irr
from tests.support.tenants import SeedTenant

from hesabketab.kernel.http.errors import ErrorCode, ProblemError
from hesabketab.rules.domain.evaluation import (
    Override,
    PackageRef,
    ParamValue,
    RuleData,
    RuleScope,
    RuleTable,
)
from hesabketab.rules.domain.values import REDENOMINATION_KEY
from hesabketab.rules.infra.base import definition_of

pytestmark = pytest.mark.db
SHARED = settings(max_examples=60, suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
START = date(2026, 3, 11)
DAYS = 24
WAGE, DIVISOR, CARD = "payroll.wage.min_daily", "payroll.time.hourly_divisor", "payroll.ssi.employee_rate"
LEAVE = "payroll.leave.hours_per_day"  # کلید بی کف و سقف: جایگزین بی مقدار رسمی هم کار می‌کند
WORKSHOPS = (uuid4(), uuid4())

ERRORS = {
    "HK_RULES_KEY_UNKNOWN": ErrorCode.RULES_PARAMETER_UNKNOWN,
    "HK_RULES_NO_ACTIVE_PACKAGE": ErrorCode.RULES_PARAMETER_UNAVAILABLE,
    "HK_RULES_NO_VALUE": ErrorCode.RULES_PARAMETER_UNAVAILABLE,
    "HK_RULES_PACKAGE_STALE": ErrorCode.RULES_PACKAGE_STALE,
    "HK_RULES_UNIT_UNSUPPORTED": ErrorCode.RULES_VALUE_UNIT_UNSUPPORTED,
}
# هر پرسش در یک تابع موقت: خطای قاعده پاسخ است، نه پایان تراکنش
ASK = """
CREATE FUNCTION pg_temp.ask(p_key text, p_on date, p_company uuid, p_workshop uuid) RETURNS jsonb LANGUAGE plpgsql AS $$
BEGIN
  RETURN jsonb_build_object('value', rules.effective_value(p_key, p_on, '', p_company, p_workshop));
EXCEPTION WHEN raise_exception THEN
  RETURN jsonb_build_object('error', split_part(SQLERRM, ':', 1));
END $$
"""


@dataclass
class World:
    values: list[tuple[str, int, int | None, dict[str, str]]] = field(default_factory=list)
    overrides: list[tuple[str, int, int | None, dict[str, str], str, str]] = field(default_factory=list)
    covered: int | None = None  # روز پایان پوشش بستهٔ حقوق
    general: bool = True  # بستهٔ ضریب ریال جدید فعال است
    general_covered: int | None = None  # روز پایان پوشش آن


def spans(money: st.SearchStrategy[dict[str, str]], key: str) -> st.SearchStrategy[list[Any]]:
    """بازه‌های بی هم‌پوشانی یک کلید: چند برش از پنجرهٔ آزمون، بعضی خالی."""
    cut = st.lists(st.integers(1, DAYS - 1), max_size=3, unique=True).map(sorted)

    def pieces(cuts: list[int]) -> st.SearchStrategy[list[Any]]:
        edges = [0, *cuts, None]
        one = [
            st.one_of(st.none(), st.tuples(st.just(key), st.just(first), st.just(last), money))
            for first, last in pairwise(edges)
        ]
        return st.tuples(*one).map(lambda found: [x for x in found if x is not None])

    return cut.flatmap(pieces)


AMOUNTS = st.one_of(
    st.integers(9, 12).map(lambda n: irr(str(n * 100_000))),
    st.integers(9, 12).map(lambda n: irr(str(n * 10_000), "IRT")),
    st.integers(9, 12).map(lambda n: irr(str(n * 10), "IRR_NEW")),
)
HOURS = st.sampled_from(["7", "7.33", "8"]).map(lambda v: {"v": v})
FACTORS = st.sampled_from(["10000", "1000"]).map(lambda v: {"v": v})
BASES = st.sampled_from(["company_policy", "collective_agreement"])


@st.composite
def worlds(draw: st.DrawFn) -> World:
    chosen = ((AMOUNTS, WAGE), (HOURS, DIVISOR), (HOURS, LEAVE), (FACTORS, REDENOMINATION_KEY))
    values = [piece for strategy, key in chosen for piece in draw(spans(strategy, key))]
    overrides = []
    for key, money in ((WAGE, AMOUNTS), (DIVISOR, HOURS), (LEAVE, HOURS)):
        for place in ("tenant", "company", "workshop-0", "workshop-1"):
            if draw(st.booleans()):
                overrides += [(*piece, place, draw(BASES)) for piece in draw(spans(money, key))]
    covered = st.one_of(st.none(), st.integers(1, DAYS))
    return World(values, overrides, draw(covered), draw(st.booleans()), draw(covered))


def day(n: int) -> date:
    return START + timedelta(n)


def end(n: int | None) -> date | None:
    return None if n is None else day(n)


@pytest.mark.inv("INV-RUL-09")
@pytest.mark.inv("INV-RUL-12")
@pytest.mark.inv("INV-RUL-13")
@pytest.mark.inv("INV-RUL-19")
@given(world=worlds())
@example(world=World([(LEAVE, 0, 9, {"v": "8"})], [(LEAVE, 0, None, {"v": "7"}, "company", "company_policy")]))
@example(
    world=World(
        [(DIVISOR, 0, 9, {"v": "8"}), (DIVISOR, 9, None, {"v": "7.33"})],
        [(DIVISOR, 0, None, {"v": "7"}, "company", "company_policy")],
    )
)
@example(world=World([(WAGE, 0, None, irr("1000000"))], covered=10))
@example(world=World([(LEAVE, 0, None, {"v": "8"})], [(LEAVE, 14, None, {"v": "7"}, "company", "company_policy")], 9))
@example(world=World([(LEAVE, 0, None, {"v": "8"})], [(LEAVE, 0, None, {"v": "7"}, "company", "company_policy")], 9))
@example(
    world=World(
        [(WAGE, 0, 5, irr("1000000")), (WAGE, 5, None, irr("1200000"))],
        [(WAGE, 0, None, irr("1100000"), "company", "company_policy")],
    )
)
@example(
    world=World(
        [(WAGE, 0, None, irr("1000000")), (REDENOMINATION_KEY, 6, None, {"v": "10000"})],
        [(WAGE, 0, None, irr("120", "IRR_NEW"), "workshop-0", "company_policy")],
    )
)
@example(
    world=World(
        [(WAGE, 0, None, irr("1000000")), (REDENOMINATION_KEY, 0, None, {"v": "10000"})],
        [(WAGE, 0, 14, irr("120", "IRR_NEW"), "company", "company_policy")],
        general_covered=9,
    )
)
@example(
    world=World(
        [(WAGE, 0, None, irr("1000000"))],
        [
            (WAGE, 0, None, irr("900000"), "workshop-1", "collective_agreement"),
            (WAGE, 0, None, irr("900000"), "company", "collective_agreement"),
        ],
    )
)
@SHARED
def test_python_and_sql_find_the_same_value(db: Database, tenant_a: SeedTenant, world: World) -> None:
    company = tenant_a.company_id
    payroll, general = uuid4(), uuid4()
    data = RuleData(whole_catalog=True)
    with db.admin() as conn:
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_a.id),))
        conn.execute("SET LOCAL session_replication_role = replica")  # فقط داده؛ موضوع آزمون ارزیابی است، نه نصب
        with conn.cursor(row_factory=dict_row) as cur:
            wanted = [WAGE, DIVISOR, LEAVE, CARD, REDENOMINATION_KEY]
            cur.execute("SELECT * FROM rules.param_def WHERE key = ANY (%s)", (wanted,))
            data.defs = {row["key"]: definition_of(row) for row in cur.fetchall()}
        data.packages = {d.package_code: None for d in data.defs.values()}
        for code, package_id, covers_to, active in (
            ("ir.payroll", payroll, end(world.covered), True),
            ("ir.general", general, end(world.general_covered), world.general),
        ):
            if not active:
                continue
            conn.execute(
                "INSERT INTO rules.package (id, code, version, seq, covers_from, covers_to, status, min_engine_version,"
                " payload_sha256, hksb_sha256, signer_kid, published_at, authored_by, approved_by, changelog_fa,"
                " installed_via, activated_at) VALUES (%s, %s, '1405.1', 1, %s, %s, 'active', '2026.11.0', sha256('a'),"
                " sha256('b'), 'rules-x', now(), 'نویسنده', ARRAY['بازبین'], 'آزمون', 'test_fixture', now())",
                (package_id, code, START, covers_to),
            )  # fmt: skip
            data.packages[code] = PackageRef(package_id, code, "1405.1", 1, START, covers_to)
        for key, first, last, value in world.values:
            code = data.defs[key].package_code
            if data.packages[code] is None:
                continue
            value_id, package_id = uuid4(), payroll if code == "ir.payroll" else general
            conn.execute(
                "INSERT INTO rules.param_value (id, package_id, key, effective_from, effective_to, value, source_ref,"
                " confidence) VALUES (%s, %s, %s, %s, %s, %s::jsonb, 'آزمون', 'high')",
                (value_id, package_id, key, day(first), end(last), json.dumps(value)),
            )
            data.add([ParamValue(value_id, package_id, key, "", day(first), end(last), value, "high", "آزمون")])
        for key, first, last, value, place, basis in world.overrides:
            level = place.partition("-")[0]
            workshop = WORKSHOPS[int(place[-1])] if level == "workshop" else None
            at = None if level == "tenant" else company
            override_id = uuid4()
            conn.execute(
                "INSERT INTO rules.param_override (tenant_id, id, scope_level, company_id, workshop_ref, key,"
                " effective_from, effective_to, value, basis_kind, basis_ref, created_by, approved_by)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, 'آزمون', %s, %s)",
                (tenant_a.id, override_id, level, at, workshop, key, day(first), end(last), json.dumps(value), basis,
                 tenant_a.owner.user_id, uuid4()),
            )  # fmt: skip
            kept = Override(override_id, level, at, workshop, key, "", day(first), end(last), value, basis, "آزمون")
            data.add([], [kept])
        for key in data.defs:
            data.loaded(key)
        conn.execute(ASK)
        scopes: list[tuple[UUID | None, UUID | None]] = [
            (None, None), (company, None), (company, WORKSHOPS[0]), (company, WORKSHOPS[1]), (uuid4(), None),
        ]  # fmt: skip
        for key in data.defs:
            for at, workshop in scopes:
                table = RuleTable(data, RuleScope(at, workshop))
                asked = conn.execute(
                    "SELECT pg_temp.ask(%s, %s::date + n, %s, %s) FROM generate_series(-1, %s) n ORDER BY n",
                    (key, START, at, workshop, DAYS),
                ).fetchall()
                assert [told(row[0]) for row in asked] == [answer(table, key, day(n)) for n in range(-1, DAYS + 1)]
                assert_ranges(table, key)
        conn.rollback()


def assert_ranges(table: RuleTable, key: str) -> None:
    """مقدارهای یک دوره همان مقدارهای روزبه‌روز است و مقدار رسمی پشت جایگزین‌ها کم و زیاد ندارد (INV-RUL-13)."""
    first, last = day(2), day(DAYS - 3)
    daily = [answer(table, key, day(n)) for n in range(2, DAYS - 2)]
    if errors := [one for one in daily if isinstance(one, ErrorCode)]:
        with pytest.raises(ProblemError) as caught:
            table.ranges([key], first, last)
        assert caught.value.code in errors
        return
    found = table.ranges([key], first, last)
    assert [dict(v.value) for v in found] == [value for value, _ in runs_of(table, key, first, last)]
    official = {v.value_id for one in found for v in (one, *one.replaced) if v.value_id is not None}
    legal = {law(table, key, day(n)) for n in range(2, DAYS - 2)}
    if None in legal:  # روزی از دوره فقط جایگزین دارد: پوشش رسمی نیمه‌کاره گزارش نمی‌شود
        assert not any(v.replaced for v in found)
    else:
        assert official == legal


def law(table: RuleTable, key: str, on: date) -> UUID | None:
    try:
        return table.statutory(key, on).value_id
    except ProblemError:
        return None


def runs_of(table: RuleTable, key: str, first: date, last: date) -> list[tuple[dict[str, Any], object]]:
    """مقدار هر روز، روزهای پشت سر هم با یک ردیف یکی شده."""
    runs: list[tuple[dict[str, Any], object]] = []
    for n in range((last - first).days + 1):
        found = table.value(key, first + timedelta(n))
        source = (found.value_id, found.override_id)
        if not runs or runs[-1][1] != source:
            runs.append((dict(found.value), source))
    return runs


def answer(table: RuleTable, key: str, on: date) -> dict[str, Any] | ErrorCode:
    try:
        return dict(table.value(key, on).value)
    except ProblemError as exc:
        return exc.code


def told(asked: Any) -> dict[str, Any] | ErrorCode:
    """پاسخ پایگاه داده؛ خطای آن همان کدی است که کاتالوگ خطا به پیشوندش داده است."""
    return ERRORS[asked["error"]] if "error" in asked else asked["value"]
