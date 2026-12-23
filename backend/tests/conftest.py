"""fixtureهای مشترک آزمون backend (۰۱ §۹؛ docs/runbooks/dev-setup.md).

پایگاه داده: PostgreSQL 18 واقعی از `HK_TEST_PG_DSN` (پیش‌فرض خوشهٔ توسعهٔ محلی `localhost:5433` با ابرکاربر).
هر آزمون پایگاه دادهٔ خودش را با پیشوند `HK_TEST_DB_PREFIX` (پیش‌فرض `p0b_`) و دستور R-DB می‌سازد و در پایان حذف
می‌کند. فایل‌های SQL طراحی از `HK_DESIGN_SQL_DIR` یا `docs/design/sql` مخزن خوانده می‌شوند.
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Callable, Iterator
from urllib.parse import urlsplit

import psycopg
import pytest
from hypothesis import HealthCheck, settings
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from hesabketab.kernel.db.migrate import upgrade
from hesabketab.kernel.modules import Plane

settings.register_profile("dev", max_examples=50, deadline=None)
settings.register_profile("ci", max_examples=100, deadline=None, suppress_health_check=[HealthCheck.too_slow])
settings.register_profile("nightly", max_examples=1000, deadline=None, suppress_health_check=[HealthCheck.too_slow])
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))

ADMIN_DSN = os.environ.get("HK_TEST_PG_DSN", "postgresql://postgres:postgres@localhost:5433/postgres")
DB_PREFIX = os.environ.get("HK_TEST_DB_PREFIX", "p0b_")
LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1"})


def dsn_for(database: str, *, user: str | None = None, password: str | None = None, base: str = ADMIN_DSN) -> str:
    overrides: dict[str, str] = {"dbname": database}
    if user is not None:
        overrides["user"] = user
        overrides["password"] = password if password is not None else user
    return make_conninfo(base, **overrides)


def unique_name(purpose: str) -> str:
    return f"{DB_PREFIX}{purpose}_{secrets.token_hex(4)}"


def create_database(name: str) -> str:
    """R-DB: UTF8، template0، collation C. اگر از اجرای قبلی مانده باشد اول حذف می‌شود."""
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
        conn.execute(
            sql.SQL("CREATE DATABASE {} ENCODING 'UTF8' TEMPLATE template0 LC_COLLATE 'C' LC_CTYPE 'C.UTF-8'").format(
                sql.Identifier(name)
            )
        )
    return dsn_for(name)


def drop_database(name: str) -> None:
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def ensure_dev_login(role: str) -> None:
    """همان کار dev_roles.sql برای یک نقش (رمز = نام نقش)، فقط روی خوشهٔ محلی توسعه و فقط اگر ورود ممکن نیست."""
    try:
        with psycopg.connect(dsn_for("postgres", user=role), connect_timeout=5):
            return
    except psycopg.OperationalError:
        pass
    host = str(conninfo_to_dict(ADMIN_DSN).get("host") or urlsplit(ADMIN_DSN).hostname or "")
    if host not in LOCAL_HOSTS and not host.startswith("/"):
        pytest.fail(f"role {role} cannot log in on {host}; run dev_roles.sql there (dev clusters only)")
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(role)))


@pytest.fixture
def runtime_dsn() -> Callable[[str, str], str]:
    """DSN ورود با یک نقش زمان اجرا (رمز توسعه = نام نقش) به پایگاه داده‌ای که نامش داده شده."""

    def factory(database: str, role: str) -> str:
        ensure_dev_login(role)
        return dsn_for(database, user=role)

    return factory


@pytest.fixture
def make_database() -> Iterator[Callable[[str], tuple[str, str]]]:
    """کارخانهٔ پایگاه دادهٔ تازه: (نام، DSN ابرکاربر). همه در پایان آزمون حذف می‌شوند."""
    created: list[str] = []

    def factory(purpose: str) -> tuple[str, str]:
        name = unique_name(purpose)
        dsn = create_database(name)
        created.append(name)
        return name, dsn

    yield factory
    for name in created:
        drop_database(name)


@pytest.fixture(scope="session")
def data_plane_db() -> Iterator[tuple[str, str]]:
    """پایگاه دادهٔ صفحهٔ داده پس از `hk migrate` (baseline کامل)؛ فقط‌خواندنی برای آزمون‌ها."""
    name = unique_name("data")
    dsn = create_database(name)
    try:
        upgrade(Plane.DATA, dsn, deployment="test")
        # بی آمار (تا autovacuum برسد) آزمون دفتر کل روی کپی همین پایگاه به‌جای چند ثانیه چند دقیقه طول می‌کشد
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("ANALYZE")
        yield name, dsn
    finally:
        drop_database(name)


@pytest.fixture(scope="session")
def control_plane_db() -> Iterator[tuple[str, str]]:
    name = unique_name("ctrl")
    dsn = create_database(name)
    try:
        upgrade(Plane.CONTROL, dsn, deployment="test")
        yield name, dsn
    finally:
        drop_database(name)
