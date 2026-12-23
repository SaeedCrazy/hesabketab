"""کمک آزمون‌های امنیت پایگاه داده: اجرای `core.security_lint()` و کاشتن نقضی که lint باید ببیند."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from tests.support.database import Database


def lint(db: Database, *problems: str) -> list[tuple[object, ...]]:
    """ردیف‌های `(object, problem)` همان مشکل‌ها؛ فهرست خالی یعنی پاک."""
    with db.admin() as conn:
        return _lint(conn, problems)


def _lint(conn: psycopg.Connection[tuple[object, ...]], problems: tuple[str, ...]) -> list[tuple[object, ...]]:
    query = "SELECT object, problem FROM core.security_lint() WHERE problem = ANY (%s) ORDER BY 1, 2"
    return conn.execute(query, (list(problems),)).fetchall()


@contextmanager
def planted(db: Database, *statements: str) -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    """DDL نادرست در تراکنشی که همیشه برمی‌گردد: ثابت می‌کند lint همان نقض را می‌بیند."""
    with db.admin() as conn:
        try:
            for statement in statements:
                conn.execute(statement)
            yield conn
        finally:
            conn.rollback()


def assert_caught(db: Database, problem: str, *statements: str) -> None:
    with planted(db, *statements) as conn:
        assert _lint(conn, (problem,)), f"core.security_lint() did not report {problem}"
