"""نقش واقعی برای آزمون‌های هسته: مجوز از جدول‌ها و با `AuthzService` سنجیده می‌شود، نه با مجوزسنج ساختگی."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from tests.support.authz import StandingRole
from tests.support.database import Database, clone_database, drop_database, unique_name
from tests.support.exporting import Business, Installation, installation, seed_business
from tests.support.notifications import offer_sms
from tests.support.tenants import JOINED, Member, SeedTenant, add_member

from hesabketab.core.api.authz import AuthzService
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.http.authorizer import configure_authorizer
from hesabketab.kernel.settings import Settings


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


@pytest.fixture
def target_db(template_database: str) -> Iterator[Database]:
    """پایگاه دادهٔ نصب دوم: همان ساختار، بی هیچ مستأجری. درون‌ریزی با `hk_migrator` و بی ابرکاربر کار می‌کند، چون خود
    مهاجرت مالکیت همهٔ اشیاء را به او داده است (۰۱ D-06؛ 99_cross_fk §۷-ب)."""
    name = unique_name("dst")
    clone_database(template_database, name)
    try:
        yield Database(name)
    finally:
        drop_database(name)


@pytest.fixture
def home(app_settings: Settings, db: Database, tmp_path: Path) -> Installation:
    """نصبی که از آن صادر می‌شود، با کلید امضا و ذخیره‌ساز خودش."""
    return installation(app_settings, db, tmp_path / "home")


@pytest.fixture
def away(app_settings: Settings, target_db: Database, tmp_path: Path) -> Installation:
    offer_sms(target_db)  # کاتالوگ دو نصب هم‌نسخه یکی است
    return installation(app_settings, target_db, tmp_path / "away")


@pytest.fixture
async def shop(home: Installation, tenant_a: SeedTenant, db_router: DbRouter) -> Business:
    """کسب‌وکاری که در هر جدول core ردیف دارد."""
    return await seed_business(home, tenant_a)
