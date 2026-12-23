"""پایگاه‌های آزمون: ساخت، کپی از الگو، ورود با نقش زمان اجرا.

همهٔ SQL طراحی یک بار در نشست pytest با `hk migrate` در «پایگاه الگو» اعمال می‌شود و هر پایگاه دیگر با `CREATE DATABASE …
TEMPLATE` کپی آن است (چند ده برابر سریع‌تر). به خود الگو هیچ آزمونی وصل نمی‌شود، چون PostgreSQL پایگاهی را که اتصال باز
دارد کپی نمی‌کند.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from urllib.parse import urlsplit

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

ADMIN_DSN = os.environ.get("HK_TEST_PG_DSN", "postgresql://postgres:postgres@localhost:5433/postgres")
DB_PREFIX = os.environ.get("HK_TEST_DB_PREFIX", "p0b_")
LOCAL_HOSTS = frozenset({"", "localhost", "127.0.0.1", "::1"})
_known_logins: set[str] = set()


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


def clone_database(source: str, name: str) -> str:
    """کپی کامل (اسکیما، داده، آمار). با راهبرد FILE_COPY، چون پایگاه الگو بزرگ است و WAL نمی‌خواهیم."""
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {} STRATEGY FILE_COPY").format(
                sql.Identifier(name), sql.Identifier(source)
            )
        )
    return dsn_for(name)


def drop_database(name: str) -> None:
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def ensure_dev_login(role: str) -> None:
    """همان کار dev_roles.sql برای یک نقش (رمز = نام نقش)، فقط روی خوشهٔ محلی توسعه و فقط اگر ورود ممکن نیست."""
    if role in _known_logins:
        return
    try:
        with psycopg.connect(dsn_for("postgres", user=role), connect_timeout=5):
            _known_logins.add(role)
            return
    except psycopg.OperationalError:
        pass
    host = str(conninfo_to_dict(ADMIN_DSN).get("host") or urlsplit(ADMIN_DSN).hostname or "")
    if host not in LOCAL_HOSTS and not host.startswith("/"):
        pytest.fail(f"role {role} cannot log in on {host}; run dev_roles.sql there (dev clusters only)")
    with psycopg.connect(ADMIN_DSN, autocommit=True) as conn:
        conn.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(role)))
    _known_logins.add(role)


@dataclass(frozen=True, slots=True)
class Database:
    """یک پایگاه صفحهٔ داده. آزمون با نقش زمان اجرا وارد می‌شود؛ `admin_dsn` فقط برای آماده‌سازی و آزمون دستکاری است."""

    name: str

    @property
    def admin_dsn(self) -> str:
        return dsn_for(self.name)

    def dsn(self, role: str = "hk_app") -> str:
        ensure_dev_login(role)
        return dsn_for(self.name, user=role)

    def connect(self, role: str = "hk_app") -> psycopg.Connection[tuple[object, ...]]:
        return psycopg.connect(self.dsn(role))

    def admin(self) -> psycopg.Connection[tuple[object, ...]]:
        return psycopg.connect(self.admin_dsn)
