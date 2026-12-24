"""نقش واقعی برای آزمون‌های هسته: مجوز از جدول‌ها و با `AuthzService` سنجیده می‌شود، نه با مجوزسنج ساختگی."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from tests.support.authz import StandingRole
from tests.support.database import Database
from tests.support.tenants import JOINED, Member, SeedTenant, add_member

from hesabketab.core.api.authz import AuthzService
from hesabketab.kernel.http.authorizer import configure_authorizer


@pytest.fixture
def members_can(request: pytest.FixtureRequest, db: Database) -> Iterator[StandingRole]:
    """`members_can({"core.member.read"})`: هر عضو عادی کسب‌وکارهای این آزمون، چه پیش از این آمده باشد و چه بعداً، نقشی با
    درست همین مجوزها دارد. صدا زدن دوباره جای نقش پیشین را می‌گیرد. مالک همه‌چیز را دارد."""
    seeded = [request.getfixturevalue(name) for name in ("tenant_a", "tenant_b") if name in request.fixturenames]
    previous = configure_authorizer(AuthzService())
    role = StandingRole(db, seeded)
    JOINED.append(role.give)
    try:
        yield role
    finally:
        JOINED.remove(role.give)
        configure_authorizer(previous)


@pytest.fixture
def real_authorizer() -> Iterator[None]:
    """`AuthzService` واقعی بی نقش آماده: آزمون خودش نقش می‌سازد و می‌دهد."""
    previous = configure_authorizer(AuthzService())
    try:
        yield
    finally:
        configure_authorizer(previous)


@pytest.fixture
def worker(db: Database, tenant_a: SeedTenant) -> Member:
    """عضوی عادی که مالک نیست؛ مجوزش را `members_can` می‌دهد."""
    return add_member(db, tenant_a, "کارمند")
