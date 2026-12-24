"""پوشاندن فیلد محافظت‌شده (INV-AUTHZ-06) و چند قاعدهٔ خالص مجوز که پایگاه داده نمی‌خواهند."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from hesabketab.core.domain.authz import (
    Caller,
    Catalog,
    EffectivePermissions,
    FieldGuard,
    Grant,
    PermissionDef,
    StaticConflict,
    mask_value,
)
from hesabketab.kernel.http.authorizer import ScopeRef

A, B = UUID(int=1), UUID(int=2)
NOW = datetime(2026, 12, 24, tzinfo=UTC)
NOWHERE = ScopeRef()
READ, WRITE, SALARY, SEE = "parties.identity.read", "parties.party.update", "payroll.salary.read", "parties.party.read"
CATALOG = Catalog(
    {
        READ: PermissionDef(READ, "parties", "k", "sensitive", frozenset({"company"})),
        WRITE: PermissionDef(WRITE, "parties", "k", "normal", frozenset({"company"}), allow_impersonation_write=True),
        SALARY: PermissionDef(SALARY, "payroll", "k", "critical", frozenset({"company"})),
        SEE: PermissionDef(SEE, "parties", "k"),
    },
    {
        "parties.party": (
            FieldGuard("parties.party", "national_id", READ, WRITE, "partial_last4", is_secret=True),
            FieldGuard("parties.party", "phone", READ, None, "partial_last4"),
            FieldGuard("parties.party", "note", READ, WRITE, "redact"),
            FieldGuard("parties.party", "score", READ, WRITE, "null"),
            FieldGuard("parties.party", "email", READ, WRITE, "omit"),
            FieldGuard("parties.party", "salary", SALARY, SALARY, "omit"),
        )
    },
)
PARTY: dict[str, Any] = {
    "id": "x", "national_id": "0012345678", "phone": "09120000000", "note": "بدحساب", "score": 12,
    "email": "a@example.com", "salary": "900",
}  # fmt: skip


def effective(
    *permissions: str, scopes: dict[str, frozenset[UUID]] | None = None, **caller: Any
) -> EffectivePermissions:
    grant = Grant(frozenset(permissions), scopes or {})
    return EffectivePermissions(A, B, (grant,), CATALOG, Caller(**caller))


@pytest.mark.inv("INV-AUTHZ-06")
def test_inv_authz_06_a_guarded_field_leaves_only_with_its_permission() -> None:
    masked = effective(SEE).mask("parties.party", PARTY)
    assert masked == {"id": "x", "national_id": "****5678", "phone": "****0000", "note": "***", "score": None}
    shown = effective(SEE, READ).mask("parties.party", PARTY)
    assert shown == {k: v for k, v in PARTY.items() if k != "salary"}
    assert effective(SEE, READ, SALARY, stepped_up=True).mask("parties.party", PARTY) == PARTY
    # حقوق بحرانی است: بی عامل دوم تازه دیده نمی‌شود، هرچند مجوزش هست
    assert "salary" not in effective(SEE, READ, SALARY).mask("parties.party", PARTY)
    assert effective().mask("parties.other", PARTY) == PARTY  # این منبع محافظی ندارد
    assert PARTY["national_id"] == "0012345678"  # اصل دست نمی‌خورد


@pytest.mark.inv("INV-AUTHZ-06")
def test_a_permission_of_another_company_does_not_show_the_field() -> None:
    limited = effective(READ, scopes={"company": frozenset({A})})
    assert limited.mask("parties.party", PARTY, ScopeRef(company_id=A))["email"] == "a@example.com"
    for scope in (ScopeRef(company_id=B), ScopeRef(), None):
        assert "email" not in limited.mask("parties.party", PARTY, scope)


@pytest.mark.inv("INV-AUTHZ-06")
@pytest.mark.parametrize("mode", ["read_only", "read_write"])
def test_impersonation_masks_secrets(mode: str) -> None:
    """پشتیبان به‌جای کاربری که همه‌چیز را می‌بیند: فیلد محرمانه حتی پوشیده هم نمی‌آید."""
    support = effective(SEE, READ, WRITE, support=mode).mask("parties.party", PARTY)
    assert "national_id" not in support
    assert support["email"] == "a@example.com"


@pytest.mark.inv("INV-AUTHZ-06")
def test_a_guarded_field_is_written_only_with_its_permission() -> None:
    def locked(who: EffectivePermissions, *fields: str, scope: ScopeRef = NOWHERE) -> list[str]:
        needed = CATALOG.needed_to_write("parties.party", fields)
        return [name for name, permission in needed.items() if not who.allows(permission, scope)]

    assert locked(effective(SEE), "id", "national_id") == ["national_id"]
    assert locked(effective(READ), "id", "national_id") == ["national_id"]
    assert locked(effective(WRITE), "id", "national_id") == []
    assert locked(effective(SEE), "id") == []
    # محافظ بی مجوز نوشتن جدا: دست‌کم باید آن را ببیند، وگرنه همان مقدار پوشیده را پس می‌نوشت
    assert locked(effective(WRITE), "phone") == ["phone"]
    assert locked(effective(READ), "phone") == []
    limited = effective(WRITE, scopes={"company": frozenset({A})})
    assert locked(limited, "id", "national_id", scope=ScopeRef(company_id=A)) == []
    assert locked(limited, "id", "national_id", scope=ScopeRef(company_id=B)) == ["national_id"]
    assert CATALOG.needed_to_write("no.such", ["phone"]) == {}


@pytest.mark.inv("INV-AUTHZ-06")
def test_a_short_value_is_not_mostly_shown() -> None:
    assert mask_value("partial_last4", "6037991199500590") == "****0590"
    assert mask_value("partial_last4", "123456789") == "****6789"
    assert mask_value("partial_last4", "12345678") == "****"  # نیمی از یک شمارهٔ کوتاه لو نمی‌رود
    assert mask_value("partial_last4", 1234567890) == "****7890"
    assert mask_value("redact", "راز") == "***"
    assert mask_value("redact", None) is None  # نبودن مقدار راز نیست
    assert mask_value("null", "راز") is None


def test_nobody_gives_more_than_one_grant_of_theirs_covers() -> None:
    soon, later = NOW + timedelta(days=1), NOW + timedelta(days=9)
    company, branch = {"company": frozenset({A})}, {"branch": frozenset({B})}
    one = EffectivePermissions(A, B, (Grant(frozenset({READ}), company, valid_to=soon),), CATALOG)
    assert one.missing([READ], company, soon) == []
    assert one.missing([READ], {**company, **branch}, soon) == []  # تنگ‌تر آزاد است
    assert one.missing([READ], {}, soon) == [READ]  # «همه‌جا» بیش از یک شرکت است
    assert one.missing([READ], {"company": frozenset({A, B})}, soon) == [READ]
    assert one.missing([READ], company, later) == [READ]
    assert one.missing([READ], company, None) == [READ]
    assert one.missing([READ, WRITE, "core.no.such"], company, soon) == ["core.no.such", WRITE]
    # دو انتساب که هرکدام نیمی را می‌پوشانند با هم یک اجازه نمی‌شوند
    two = EffectivePermissions(
        A,
        B,
        (Grant(frozenset({READ}), company), Grant(frozenset({READ}), {"company": frozenset({B})})),
        CATALOG,
    )
    assert two.missing([READ], {"company": frozenset({A, B})}, None) == [READ]


def test_the_two_sides_of_a_static_rule() -> None:
    rule = StaticConflict(A, "r", "قاعده", READ, WRITE)
    here, there = {"company": frozenset({A})}, {"company": frozenset({B})}
    both = [Grant(frozenset({READ}), here), Grant(frozenset({WRITE}), there)]
    assert rule.broken_by(both, CATALOG)
    assert rule.broken_by([Grant(None)], CATALOG)
    assert not rule.broken_by([both[0]], CATALOG)
    local = StaticConflict(A, "r", "قاعده", READ, WRITE, company_id=A)
    assert not local.broken_by(both, CATALOG)
    assert local.broken_by([both[0], Grant(frozenset({WRITE}))], CATALOG)
    assert not StaticConflict(A, "r", "قاعده", READ, "core.no.such").broken_by([Grant(None)], CATALOG)


@pytest.mark.parametrize(
    ("first", "second", "together"),
    [
        ((None, None), (None, None), True),
        ((None, 5), (5, None), False),  # تحویل کار: پایان یکی همان آغاز دیگری است
        ((None, 6), (5, None), True),
        ((5, 8), (1, 5), False),
        ((5, 8), (1, 6), True),
        ((1, 9), (3, 4), True),
        ((9, None), (None, 3), False),
    ],
)
def test_two_periods_that_never_meet_break_no_rule(
    first: tuple[int | None, int | None], second: tuple[int | None, int | None], together: bool
) -> None:
    def day(number: int | None) -> datetime | None:
        return None if number is None else NOW + timedelta(days=number)

    one, other = (
        Grant(frozenset({code}), valid_from=day(start), valid_to=day(end))
        for code, (start, end) in ((READ, first), (WRITE, second))
    )
    rule = StaticConflict(A, "r", "قاعده", READ, WRITE)
    assert rule.broken_by([one, other], CATALOG) is together
    assert rule.broken_by([other, one], CATALOG) is together


@pytest.mark.parametrize(
    ("caller", "allowed"),
    [
        ({}, {READ, WRITE, SALARY, SEE}),
        ({"api_key": frozenset({READ, "core.no.such"})}, {READ}),
        ({"api_key": frozenset()}, set()),
        ({"support": "read_only"}, {READ, SALARY, SEE}),
        ({"support": "read_write"}, {READ, SALARY, SEE, WRITE}),
        ({"support": "read_write", "api_key": frozenset({WRITE})}, {WRITE}),
    ],
)
def test_a_credential_only_narrows(caller: dict[str, Any], allowed: set[str]) -> None:
    person = effective(READ, WRITE, SALARY, SEE, **caller)
    assert {code for code in CATALOG.permissions if person.holds(code)} == allowed
    assert not effective(SEE, **caller).holds(READ)


@pytest.mark.inv("INV-AUTHZ-07")
def test_what_needs_a_fresh_second_factor() -> None:
    manage, export = "core.role.manage", "core.export.create"
    catalog = Catalog(
        {code: PermissionDef(code, "core", "k", "critical") for code in (manage, export)} | dict(CATALOG.permissions)
    )
    person = EffectivePermissions(A, B, (Grant(None),), catalog)
    assert person.needs_step_up(manage, writing=True)
    assert not person.needs_step_up(manage, writing=False)  # دیدن فهرست نقش‌ها نوشتن نیست
    assert person.needs_step_up(export, writing=False)
    assert person.needs_step_up(SALARY, writing=False)
    assert not person.needs_step_up(READ, writing=True)
    fresh = EffectivePermissions(A, B, (Grant(None),), catalog, Caller(stepped_up=True))
    assert not any(fresh.needs_step_up(code, writing=True) for code in catalog.permissions)


@pytest.mark.parametrize("code", ["sales.report.export", "sales.report.download", "core.export.read"])
def test_support_takes_no_data_out_even_if_the_catalogue_allows_it(code: str) -> None:
    """تصمیم مالک D4-2 به ستون `allow_impersonation_write` کاتالوگ بسته نیست."""
    catalog = Catalog({code: PermissionDef(code, "sales", "k", allow_impersonation_write=True)})
    for mode in ("read_only", "read_write"):
        assert not EffectivePermissions(A, B, (Grant(None),), catalog, Caller(support=mode)).holds(code)
    assert EffectivePermissions(A, B, (Grant(None),), catalog).holds(code)
