"""زمینهٔ درخواست (برنامهٔ فاز ۱ §۱.۳)."""

from __future__ import annotations

from uuid import UUID

import pytest
from tests.support.doubles import TENANT, USER

from hesabketab.kernel.context import Principal, RequestContext, TenantStatus, WriteScope, normalize_ip

JOB, TOKEN = UUID(int=1), UUID(int=2)


@pytest.mark.parametrize(
    ("kind", "ids", "message"),
    [
        ("user", {}, "needs user_id"),
        ("service", {}, "needs user_id"),
        ("device", {}, "needs device_id"),
        ("system", {"user_id": USER}, "has no user_id"),
    ],
)
def test_principal_is_consistent(kind: str, ids: dict[str, UUID], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Principal(kind=kind, **{"user_id": None, **ids})  # type: ignore[arg-type]


def test_principal_id_is_the_owner_of_idempotency_keys() -> None:
    assert Principal(kind="user", user_id=USER).id == USER
    assert Principal(kind="service", user_id=USER, api_key_id=JOB).id == JOB
    assert Principal(kind="device", user_id=None, device_id=TOKEN).id == TOKEN
    assert RequestContext.system(TENANT, request_id="r").principal.id is None


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        ("203.0.113.7", "203.0.113.7"),
        (" 203.0.113.7:51234 ", "203.0.113.7"),
        ("fe80::1%eth0", "fe80::1"),
        ("[2001:DB8::1]:443", "2001:db8::1"),
        ("::ffff:203.0.113.7", "::ffff:203.0.113.7"),
        ("203.0.113.7/24", None),
        ("unknown", None),
        ("testclient", None),
        ("", None),
        (None, None),
    ],
)
def test_the_client_address_always_fits_the_column(given: str | None, stored: str | None) -> None:
    """ستون `inet` نشانی بدشکل را رد می‌کند و همراه آن همهٔ تراکنش ممیزی‌دار را."""
    assert normalize_ip(given) == stored
    assert RequestContext("req-1", TENANT, Principal(kind="user", user_id=USER), ip=given).ip == stored


def test_only_active_and_provisioning_tenants_are_writable() -> None:
    assert {s for s in TenantStatus if s.writable} == {TenantStatus.ACTIVE, TenantStatus.PROVISIONING}


@pytest.mark.parametrize(
    ("scope", "guc"),
    [
        (WriteScope.job(JOB, TOKEN), f"job:{JOB}"),
        (WriteScope.delivery(JOB, "tax.moadian", "w1"), f"delivery:{JOB}:tax.moadian"),
        (WriteScope.route("core.support_grant"), "route:core.support_grant"),
        (WriteScope.desired_state(), "desired_state"),
    ],
)
def test_write_scope_names_what_the_database_checks(scope: WriteScope, guc: str) -> None:
    assert scope.guc == guc
    assert scope.allows(TenantStatus.READ_ONLY)
    assert scope.allows(TenantStatus.SUSPENDED)
    assert not scope.allows(TenantStatus.ARCHIVED)
    assert scope.allows(TenantStatus.EXPORTING) is (scope.kind != "route")
