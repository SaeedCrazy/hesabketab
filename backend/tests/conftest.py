"""fixtureهای مشترک آزمون backend (۰۱ §۹؛ docs/runbooks/dev-setup.md).

پایگاه داده: PostgreSQL 18 واقعی از `HK_TEST_PG_DSN` (پیش‌فرض خوشهٔ توسعهٔ محلی `localhost:5433` با ابرکاربر). SQL طراحی
(`HK_DESIGN_SQL_DIR` یا `docs/design/sql` مخزن) یک بار در نشست در پایگاه الگو اعمال می‌شود و بقیه کپی آن‌اند
(`tests/support/database.py`). نام همه با `HK_TEST_DB_PREFIX` آغاز و در پایان حذف می‌شود.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable, Collection, Iterator, Mapping
from contextlib import suppress
from typing import Any
from uuid import UUID

import psycopg
import pytest
import structlog
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, settings
from tests.support import tenants, writes
from tests.support.authz import AllowPermissions
from tests.support.clock import FrozenClock
from tests.support.database import (
    Database,
    clone_database,
    cluster_lock,
    create_database,
    drop_database,
    dsn_for,
    ensure_dev_login,
    ensure_template,
    unique_name,
)
from tests.support.sms import FakeSms
from tests.support.tenants import SeedTenant

from hesabketab import registry
from hesabketab.app import create_app
from hesabketab.kernel.context import RequestContext, TxMode
from hesabketab.kernel.db.engine import DbRouter
from hesabketab.kernel.db.migrate import upgrade
from hesabketab.kernel.db.uow import UnitOfWork, configure_db_router, unit_of_work
from hesabketab.kernel.http.authorizer import configure_authorizer
from hesabketab.kernel.modules import Plane, Role
from hesabketab.kernel.settings import DbSettings, SecretRef, Settings

# ۰۱ §۹: سریع ۵۰، CI ۲۰۰ (بذر ثابت تا قرمزی تکرارپذیر باشد)، شبانه ۲۰۰۰
settings.register_profile("dev", max_examples=50, deadline=None)
settings.register_profile(
    "ci", max_examples=200, deadline=None, derandomize=True, suppress_health_check=[HealthCheck.too_slow]
)
settings.register_profile("nightly", max_examples=2000, deadline=None, suppress_health_check=[HealthCheck.too_slow])
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))
# INV-ARCH-08: هر دستور نوشتنی که کد محصول در هر آزمونی اجرا می‌کند سنجیده می‌شود
writes.install()


@pytest.fixture(autouse=True)
def _log_configuration(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """هر آزمون با پیکربندی پیش‌فرض structlog آغاز می‌شود.

    `configure_logging()` محصول logger را در نخستین استفاده نگه می‌دارد؛ در آزمون آن logger سراسری می‌ماند و
    `capture_logs()` آزمون‌های بعدی همان کارگر چیزی نمی‌بیند.
    """
    configure = structlog.configure
    monkeypatch.setattr(structlog, "configure", lambda **kw: configure(**kw | {"cache_logger_on_first_use": False}))
    yield
    structlog.reset_defaults()


# ---------------------------------------------------------------- پایگاه داده


@pytest.fixture
def runtime_dsn() -> Callable[[str, str], str]:
    """DSN ورود با یک نقش زمان اجرا (رمز توسعه = نام نقش) به پایگاه داده‌ای که نامش داده شده."""

    def factory(database: str, role: str) -> str:
        ensure_dev_login(role)
        return dsn_for(database, user=role)

    return factory


@pytest.fixture
def make_database() -> Iterator[Callable[[str], tuple[str, str]]]:
    """کارخانهٔ پایگاه دادهٔ خالی: (نام، DSN ابرکاربر). همه در پایان آزمون حذف می‌شوند."""
    created: list[str] = []

    def factory(purpose: str) -> tuple[str, str]:
        name = unique_name(purpose)
        dsn = create_database(name)
        created.append(name)
        return name, dsn

    yield factory
    for name in created:
        drop_database(name)


TEMPLATE = pytest.StashKey[str]()


def _worker_input(config: pytest.Config) -> dict[str, str]:
    return getattr(config, "workerinput", {})


def pytest_configure(config: pytest.Config) -> None:
    config.stash[TEMPLATE] = _worker_input(config).get("hk_template") or unique_name("tpl")


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: Any) -> None:
    """گرداننده xdist نام یک الگوی مشترک را به هر کارگر می‌دهد."""
    node.workerinput["hk_template"] = node.config.stash[TEMPLATE]


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session: pytest.Session) -> None:
    """الگو پس از پایان همهٔ کارگرها حذف می‌شود؛ اجرای بی پایگاه به خوشه نیازی ندارد."""
    if not _worker_input(session.config):
        with suppress(psycopg.OperationalError):
            drop_database(session.config.stash[TEMPLATE])


@pytest.fixture(scope="session")
def template_database(request: pytest.FixtureRequest) -> str:
    """پایگاه الگو پس از `hk migrate` (baseline کامل). فقط برای کپی: هیچ آزمونی به آن وصل نمی‌شود."""
    name = request.config.stash[TEMPLATE]
    ensure_template(name, lambda dsn: upgrade(Plane.DATA, dsn, deployment="test"))
    return name


@pytest.fixture(scope="session")
def data_plane_db(template_database: str) -> Iterator[tuple[str, str]]:
    """یک کپی مشترک نشست: (نام، DSN ابرکاربر). آزمون دادهٔ خودش را در مستأجر تازهٔ خودش می‌نویسد."""
    name = unique_name("data")
    dsn = clone_database(template_database, name)
    try:
        yield name, dsn
    finally:
        drop_database(name)


@pytest.fixture(scope="session")
def control_plane_db() -> Iterator[tuple[str, str]]:
    name = unique_name("ctrl")
    dsn = create_database(name)
    try:
        with cluster_lock():
            upgrade(Plane.CONTROL, dsn, deployment="test")
        yield name, dsn
    finally:
        drop_database(name)


@pytest.fixture
def db(request: pytest.FixtureRequest) -> Iterator[Database]:
    """پایگاه صفحهٔ دادهٔ آزمون: کپی مشترک نشست، یا با `@pytest.mark.fresh_db` کپی تازهٔ همان آزمون.

    `fresh_db` برای آزمونی است که حالت سراسری دارد (claim صف، زمان‌بند، چند سلول) یا SQL پایگاه را دستکاری می‌کند.
    """
    if request.node.get_closest_marker("fresh_db") is None:
        yield Database(request.getfixturevalue("data_plane_db")[0])
        return
    name = unique_name("own")
    clone_database(request.getfixturevalue("template_database"), name)
    try:
        yield Database(name)
    finally:
        drop_database(name)


# ---------------------------------------------------------------- مستأجر، زمینه و تراکنش


@pytest.fixture
def tenant_a(db: Database) -> SeedTenant:
    return tenants.provision(db, "a")


@pytest.fixture
def tenant_b(db: Database) -> SeedTenant:
    return tenants.provision(db, "b")


@pytest.fixture
def ctx_for() -> Callable[..., RequestContext]:
    """`ctx_for(tenant_a.owner)`؛ هر فیلد `RequestContext` با نامش قابل بازنویسی است."""
    return tenants.ctx_for


@pytest.fixture
def app_settings(db: Database, monkeypatch: pytest.MonkeyPatch) -> Settings:
    """پیکربندی صفحهٔ داده روی پایگاه همین آزمون، با نقش‌های واقعی زمان اجرا."""
    monkeypatch.setenv("HK_T_APP_DSN", db.dsn("hk_app"))
    monkeypatch.setenv("HK_T_DISPATCHER_DSN", db.dsn("hk_dispatcher"))
    return Settings(
        deployment="test",
        plane=Plane.DATA,
        role=Role.API,
        db=DbSettings(
            url_primary=SecretRef.parse("env://HK_T_APP_DSN"),
            url_dispatcher=SecretRef.parse("env://HK_T_DISPATCHER_DSN"),
        ),
    )


@pytest.fixture
async def db_router(app_settings: Settings) -> AsyncIterator[DbRouter]:
    """engineهای واقعی برای `unit_of_work()` در حلقهٔ رویداد همین آزمون."""
    router = DbRouter(app_settings)
    previous = configure_db_router(router)
    try:
        yield router
    finally:
        configure_db_router(previous)
        await router.dispose()


@pytest.fixture
async def uow(db_router: DbRouter, tenant_a: SeedTenant) -> AsyncIterator[UnitOfWork]:
    """تراکنش WRITE مالک `tenant_a`؛ در پایان آزمون برگردانده می‌شود، نه commit."""

    class Discard(Exception):  # noqa: N818 — فقط برای خروج با ROLLBACK
        pass

    try:
        async with unit_of_work(tenants.ctx_for(tenant_a.owner), TxMode.WRITE) as unit:
            yield unit
            raise Discard
    except Discard:
        pass


@pytest.fixture
def client(app_settings: Settings) -> Iterator[TestClient]:
    """کلاینت HTTP برنامهٔ واقعی صفحهٔ داده."""
    app = create_app(app_settings.plane, app_settings.role, settings=app_settings)
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


# ---------------------------------------------------------------- جایگزین‌ها


@pytest.fixture
def frozen_clock() -> FrozenClock:
    return FrozenClock()


@pytest.fixture
def fake_sms() -> FakeSms:
    return FakeSms()


@pytest.fixture
def allow_permissions(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[..., AllowPermissions]]:
    """`allow_permissions({"core.member.read"})` مجوزسنج فرایند را تا پایان آزمون عوض می‌کند.

    ترتیب fixtureها مهم نیست: `create_app()` که پس از آن اجرا شود مجوزسنج آزمون را با مجوزسنج ماژول‌ها عوض نمی‌کند.
    """
    replaced = []

    def allow(
        permissions: Collection[str], *, scopes: Mapping[str, Collection[UUID]] | None = None
    ) -> AllowPermissions:
        authorizer = AllowPermissions(permissions, scopes=scopes)
        replaced.append(configure_authorizer(authorizer))
        monkeypatch.setattr(registry, "configure_authorizer", lambda _: authorizer)
        return authorizer

    yield allow
    if replaced:
        configure_authorizer(replaced[0])
