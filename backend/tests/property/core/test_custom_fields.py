"""فیلد سفارشی: سنجش پایتون همان سنجش پایگاه داده است و شیء ذخیره‌شده همیشه درست است (INV-CF-01)."""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any
from uuid import UUID

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from tests.support.custom_fields import add_field, add_party, documents, field_def, options, scoped, set_custom
from tests.support.database import Database
from tests.support.tenants import SeedTenant

from hesabketab.core.api.custom_fields import CustomFieldService
from hesabketab.core.domain.custom_fields import (
    CustomFieldDef,
    DataType,
    definition_problems,
    json_schema,
    normalized_value,
    value_is_valid,
)
from hesabketab.kernel.http.errors import ErrorCode, ProblemError

pytestmark = pytest.mark.db
SHARED = settings(suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow])
SERVICE = CustomFieldService()

REF = "018f2b7c-1f2a-7000-8000-000000000001"
TEXT = st.text(st.characters(codec="utf-8", exclude_characters="\x00"), max_size=12)
VALUE = st.recursive(
    st.one_of(
        st.none(),
        st.booleans(),
        st.integers(-(10**19), 10**19),
        st.integers(-20, 20),
        st.floats(-1e15, 1e15, allow_nan=False),
        TEXT,
        st.sampled_from(["a", "b", "c", "d", "12.50", "12", "-0.000001", "۱۲", "1.1234567", "2024-02-29", "2023-02-29",
                         "كتاب", "", "  ", REF, REF.upper(), "x"]),
        st.dates().map(str),
    ),
    lambda inner: st.lists(inner, max_size=4),
    max_leaves=5,
)  # fmt: skip
BOUND = st.one_of(st.none(), st.integers(-20, 20).map(Decimal))
KINDS = [kind.value for kind in DataType]


@st.composite
def fields(draw: st.DrawFn, code: str = "f0", kinds: list[str] = KINDS) -> CustomFieldDef:
    """تعریفی که خود سرویس می‌پذیرد."""
    kind = draw(st.sampled_from(kinds))
    values: dict[str, Any] = {}
    if kind in {"int", "decimal"}:
        values |= {"min_value": draw(BOUND), "max_value": draw(BOUND)}
    if kind in {"text", "long_text"}:
        values["max_length"] = draw(st.one_of(st.none(), st.integers(1, 8)))
    if kind != "long_text":
        values["is_indexed"] = draw(st.booleans())
    good = {
        "text": "پ", "long_text": "پ", "int": 3, "decimal": "3.5", "bool": True, "date": "2026-03-21", "enum": "a",
        "multi_enum": ["a"], "ref": "018f2b7c-1f2a-7000-8000-000000000001",
    }[kind]  # fmt: skip
    field = field_def(code, kind, **values)
    if draw(st.booleans()) and value_is_valid(field, good):
        field = field_def(code, kind, **values, is_required=draw(st.booleans()), default_value=good)
    return field if not definition_problems(field, {field.entity_type}) else field_def(code, kind)


@pytest.mark.inv("INV-CF-01")
@given(field=fields(), values=st.lists(VALUE, min_size=1, max_size=12))
@SHARED
def test_custom_field_db_matches_python_validator(
    db: Database, tenant_a: SeedTenant, field: CustomFieldDef, values: list[Any]
) -> None:
    """خطای پایتون نشانی فیلد دارد و خطای تریگر ندارد؛ هر اختلاف یعنی خطای گنگ یا دادهٔ نادرست."""
    check = "SELECT core.custom_field_value_valid(d, %s::jsonb) AS ok FROM core.custom_field_def d WHERE id = %s"
    with scoped(db, tenant_a.id) as conn:
        add_field(conn, tenant_a.id, field)
        for value in values:
            if value is None:
                continue  # null در هر دو سو «نبود مقدار» است و سنجیده نمی‌شود
            row = conn.execute(check, (json.dumps(value), field.id)).fetchone()
            expected = value_is_valid(field, value)
            if field.data_type is DataType.REF and not expected and isinstance(value, str):
                continue  # PostgreSQL شکل‌های دیگر uuid را هم می‌خواند؛ سرویس فقط شکل رسمی را می‌پذیرد
            assert row == {"ok": expected}, (field.data_type, value)
        conn.rollback()


RANGE = {"min_value": Decimal("-2.5"), "max_value": Decimal("99.5")}
EDGES: list[tuple[str, dict[str, Any], list[Any], list[Any]]] = [  # نوع، محدوده، پذیرفته، ردشده
    ("text", {"max_length": 3}, ["", "سهـ", "abc"], ["abcd", 7, True, ["a"], {}]),
    ("text", {}, ["x" * 200], ["x" * 201]),
    ("long_text", {}, ["x" * 4000], ["x" * 4001]),
    ("int", {}, [0, -(10**18) + 1, 10**18 - 1], [10**18, -(10**18), 1.5, "1", True]),
    ("int", RANGE, [-2, 0, 99], [-3, 100]),
    ("int", {"min_value": Decimal(1)}, [1, 10**17], [0, -1]),
    ("decimal", {}, ["0", "-0.000001", "9" * 18 + ".999999"],
     ["1.0000001", "9" * 19, "1e3", "+1", ".5", "1.", "۱۲", 1.5, 1]),
    ("decimal", RANGE, ["-2.5", "-2.500000", "99.5", "0"], ["-2.500001", "99.500001", "-3", "100"]),
    ("decimal", {"max_value": Decimal(5)}, ["5", "-1000"], ["5.000001", "99.5"]),
    ("bool", {}, [True, False], ["true", 0, 1]),
    ("date", {}, ["2024-02-29", "2028-02-29", "2026-03-21", "0001-01-01", "9999-12-31"],
     ["2023-02-29", "2100-02-29", "2026-02-30", "2026-13-01", "2026-00-10", "2026-04-31", "0000-01-01", "2026-3-21",
      "10000-01-01", "2026-03-21T00:00", "today", "۱۴۰۵-۰۱-۰۱", 20260321]),
    ("enum", {}, ["a", "c"], ["d", "A", "", 1, ["a"]]),
    ("multi_enum", {}, [[], ["a"], ["c", "a", "b"]], [["a", "a"], ["a", "b", "a"], ["a", "d"], ["a", 1], "a", {}]),
    ("ref", {}, [REF, REF.upper()], ["not-a-uuid", REF[:-1], REF + "0", "", 7]),
]  # fmt: skip


@pytest.mark.inv("INV-CF-01")
@pytest.mark.parametrize(
    ("kind", "limits", "accepted", "refused"), EDGES, ids=[f"{k}-{n}" for n, (k, *_) in enumerate(EDGES)]
)
def test_the_edges_of_every_type_are_the_same_in_both_places(
    db: Database, tenant_a: SeedTenant, kind: str, limits: dict[str, Any], accepted: list[Any], refused: list[Any]
) -> None:
    """مرزهایی که دادهٔ تصادفی به آن‌ها نمی‌رسد، یک‌یک؛ تریگر هم با نوشتن مستقیم (بی سرویس) سنجیده می‌شود."""
    field = field_def("f0", kind, **limits)
    check = "SELECT core.custom_field_value_valid(d, %s::jsonb) AS ok FROM core.custom_field_def d WHERE id = %s"
    with scoped(db, tenant_a.id) as conn:
        add_field(conn, tenant_a.id, field)
        party = add_party(conn, tenant_a, {})
        for value, expected in [(v, True) for v in accepted] + [(v, False) for v in refused]:
            assert value_is_valid(field, value) is expected, value
            assert conn.execute(check, (json.dumps(value), field.id)).fetchone() == {"ok": expected}, value
            if expected:
                with conn.transaction():
                    set_custom(conn, party, {"f0": value})
                continue
            with pytest.raises(psycopg.errors.RaiseException, match="HK_CF_INVALID_VALUE"), conn.transaction():
                set_custom(conn, party, {"f0": value})
        conn.rollback()


@pytest.mark.inv("INV-CF-01", "INV-CF-03")
@pytest.mark.parametrize(
    ("kind", "written", "stored"),
    [
        ("decimal", "12.50", "12.5"),
        ("decimal", "012.500000", "12.5"),
        ("decimal", "-0.00", "0"),
        ("decimal", "1000", "1000"),
        ("decimal", "0.000001", "0.000001"),
        ("ref", REF.upper(), REF),
        ("text", "01.50", "01.50"),
        ("int", 100, 100),
    ],
)
def test_one_value_has_one_stored_form(
    db: Database, tenant_a: SeedTenant, kind: str, written: Any, stored: Any
) -> None:
    """سرویس، نوشتن مستقیم و مقدار پیش‌فرض یک شکل ذخیره می‌کنند، پس فیلتر برابری بی نمایه هم آن را می‌یابد."""
    plain = field_def("f0", kind)
    assert normalized_value(plain, written) == stored
    usual = field_def("f1", kind, is_required=True, default_value=written)
    with scoped(db, tenant_a.id) as conn:
        for field in (plain, usual):
            add_field(conn, tenant_a.id, field)
        party = add_party(conn, tenant_a, {"f0": written})
        assert documents(conn, tenant_a.id)[party] == {"f0": stored, "f1": stored}
        set_custom(conn, party, {"f0": written, "f1": written})
        assert documents(conn, tenant_a.id)[party] == {"f0": stored, "f1": stored}
        conn.rollback()


@pytest.mark.inv("INV-CF-02")
@pytest.mark.parametrize(
    ("low", "high", "empty"),
    [("1.5", "1.7", True), ("0.2", "0.8", True), ("-0.9", "-0.1", True), ("1.5", "2", False), ("2", "2.9", False),
     ("5", "5", False), ("5", "4", True)],
)  # fmt: skip
def test_a_range_with_no_whole_number_is_not_a_range_of_an_int_field(low: str, high: str, empty: bool) -> None:
    limits = {"min_value": Decimal(low), "max_value": Decimal(high)}
    whole = field_def("f0", "int", **limits)
    assert definition_problems(whole, set()) == (["max_value"] if empty else [])
    assert empty is not any(value_is_valid(whole, n) for n in range(-10, 10))
    assert (definition_problems(field_def("f0", "decimal", **limits), set()) == []) is (Decimal(low) <= Decimal(high))
    if not empty:  # فرم همان عددهایی را می‌پذیرد که سرویس می‌پذیرد
        shape = json_schema("parties.party", [whole], frozenset())["properties"]["f0"]
        for number in range(-10, 10):
            assert (shape["minimum"] <= number <= shape["maximum"]) is value_is_valid(whole, number)


@pytest.mark.inv("INV-CF-01")
@given(data=st.data())
@SHARED
def test_what_the_service_accepts_is_stored_unchanged(db: Database, tenant_a: SeedTenant, data: st.DataObject) -> None:
    """شیء پس از سنجش سرویس همان است که تریگر می‌گذارد: بی null، با مقدار پیش‌فرض فیلد اجباری، و هر کلید معتبر."""
    defs = [data.draw(fields(code=f"f{n}"), label=f"f{n}") for n in range(data.draw(st.integers(1, 4)))]
    known = {f.code: f for f in defs}
    codes = st.sampled_from([*known, "unknown"] if data.draw(st.booleans()) else list(known))
    document = data.draw(st.dictionaries(codes, VALUE, max_size=4))
    with scoped(db, tenant_a.id) as conn:
        for field in defs:
            add_field(conn, tenant_a.id, field)
        wrong = {c for c, v in document.items() if c not in known or not _accepts(known[c], v)}
        if wrong:
            conn.rollback()
            with pytest.raises(ProblemError) as refused:
                SERVICE.validate(defs, document)
            assert refused.value.code is ErrorCode.VALIDATION_FAILED
            assert {e.pointer for e in refused.value.errors or []} == {f"/custom/{code}" for code in wrong}
            return
        clean = SERVICE.validate(defs, document)
        party = add_party(conn, tenant_a, clean)
        assert documents(conn, tenant_a.id)[party] == clean
        assert all(value_is_valid(known[code], value) for code, value in clean.items())
        assert {f.code for f in defs if f.is_required} <= set(clean)
        assert None not in clean.values()
        assert SERVICE.validate(defs, clean) == clean  # دوباره سنجیدن چیزی را عوض نمی‌کند
        conn.rollback()


def _accepts(field: CustomFieldDef, value: Any) -> bool:
    value = normalized_value(field, value)
    return value is None or value_is_valid(field, value)


@pytest.mark.inv("INV-CF-01")
@given(document=st.dictionaries(st.sampled_from(["f0", "f1", "zz"]), VALUE, max_size=3), field=fields())
@SHARED
def test_a_row_written_without_the_service_is_still_valid(
    db: Database, tenant_a: SeedTenant, field: CustomFieldDef, document: dict[str, Any]
) -> None:
    """درون‌ریزی یا کد فراموشکار مستقیم می‌نویسد: یا رد می‌شود یا آن‌چه می‌ماند معتبر است."""
    with scoped(db, tenant_a.id) as conn:
        add_field(conn, tenant_a.id, field)
        try:
            party: UUID = add_party(conn, tenant_a, document)
        except psycopg.errors.RaiseException as exc:
            assert "HK_CF_" in str(exc)  # noqa: PT017
            conn.rollback()
            return
        stored = documents(conn, tenant_a.id)[party]
        assert set(stored) <= {field.code}
        assert all(value_is_valid(field, value) or field.data_type is DataType.REF for value in stored.values())
        assert field.is_required <= (field.code in stored)
        conn.rollback()


@pytest.mark.inv("INV-CF-01")
@pytest.mark.parametrize("document", ["[]", '"x"', "null", "7"])
def test_custom_is_always_an_object(db: Database, tenant_a: SeedTenant, document: str) -> None:
    with scoped(db, tenant_a.id) as conn, pytest.raises(psycopg.Error, match=r"HK_CF_NOT_OBJECT|party_custom_check"):
        add_party(conn, tenant_a, json.loads(document))


DEFINITION = st.fixed_dictionaries(
    {
        "kind": st.sampled_from(KINDS),
        "codes": st.lists(st.sampled_from(["a", "b"]), max_size=3),
        "ref_entity": st.sampled_from([None, "parties.party"]),
        "default_value": VALUE,
        "is_required": st.booleans(),
        "is_indexed": st.booleans(),
        "min_value": BOUND,
        "max_value": BOUND,
        "max_length": st.one_of(st.none(), st.integers(1, 5)),
    }
)


@pytest.mark.inv("INV-CF-02")
@given(raw=DEFINITION)
@SHARED
def test_every_definition_the_service_accepts_is_accepted_by_the_table(
    db: Database, tenant_a: SeedTenant, raw: dict[str, Any]
) -> None:
    values = dict(raw)
    kind, codes = values.pop("kind"), values.pop("codes")
    field = field_def("f0", kind, **values, options=options(*codes))
    if definition_problems(field, {"parties.party"}):
        return
    with scoped(db, tenant_a.id) as conn:
        add_field(conn, tenant_a.id, field)
        party = add_party(conn, tenant_a, {})
        assert documents(conn, tenant_a.id)[party] == ({"f0": field.default_value} if field.is_required else {})
        set_custom(conn, party, {})
        conn.rollback()
