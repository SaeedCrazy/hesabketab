"""قرارداد همهٔ مسیرهای برنامه در برابر کاتالوگ پایگاه دادهٔ واقعی (INV-ARCH-13، INV-API-01، INV-API-07).

آزمون‌ها روی مسیرهای همهٔ نقش‌های هر دو صفحه‌اند، پس مسیر ماژول‌های بعدی هم خودبه‌خود سنجیده می‌شود.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy import ColumnClause, TableClause
from tests.support.database import Database
from tests.support.declared import declared
from tests.support.http_sample import Sample, sample_router

from hesabketab.app import create_app
from hesabketab.cli.lint_routes import catalog_rows
from hesabketab.kernel.http.errors import CATALOG
from hesabketab.kernel.http.listing import KeysetQuery
from hesabketab.kernel.http.openapi import api_routes
from hesabketab.kernel.http.route import Idem, RoutePolicy, policy_of
from hesabketab.kernel.http.surface import OPEN_PATHS
from hesabketab.kernel.modules import PLANE_ROLES, Plane

PROBES = {"system_health_live", "system_health_ready"}


def apps() -> Iterator[tuple[str, FastAPI]]:
    for plane, roles in PLANE_ROLES.items():
        for role in roles:
            yield f"{plane}/{role}", create_app(plane, role)
    sample = create_app(Plane.DATA, "api")
    sample.include_router(sample_router(Sample()), prefix="/api/v1")
    yield "sample", sample


def routes() -> list[tuple[str, APIRoute, RoutePolicy | None]]:
    return [(where, route, policy) for where, app in apps() for route, policy in api_routes(app)]


@pytest.mark.inv("INV-API-01")
def test_money_moving_routes_require_idempotency() -> None:
    moving = [(route, policy) for _, route, policy in routes() if policy is not None and policy.money_moving]
    assert moving
    assert all(policy.idempotency is Idem.REQUIRED for _, policy in moving)
    documents = {where: app.openapi() for where, app in apps()}
    marked = 0
    for document in documents.values():
        for path, item in document["paths"].items():
            for operation in item.values():
                if not operation.get("x-hk-money-moving"):
                    continue
                marked += 1
                assert operation["x-hk-idempotency"] == "required", path
                (key,) = [p for p in operation["parameters"] if p["name"] == "Idempotency-Key"]
                assert key["required"] is True
    assert marked


@pytest.mark.inv("INV-ARCH-13")
def test_every_route_declares_its_policy() -> None:
    assert {route.operation_id for _, route, policy in routes() if policy is None} == PROBES
    # نه فقط آنچه در OpenAPI است: مسیر پنهان، خام، Mount و WebSocket هم
    for where, app in apps():
        without = {
            getattr(route, "path", repr(route))
            for route in app.routes
            if not isinstance(route, APIRoute) or policy_of(route.endpoint) is None
        }
        assert without == OPEN_PATHS, where


@pytest.mark.db
@pytest.mark.inv("INV-ARCH-13")
def test_route_permissions_exist_in_catalog(db: Database) -> None:
    with db.admin() as conn:
        known = {str(code) for (code,) in conn.execute("SELECT code FROM core.permission")}
    used = {policy.permission for _, _, policy in routes() if policy is not None and policy.permission}
    assert used
    assert used <= known


@pytest.mark.db
@pytest.mark.inv("INV-ARCH-13")
@pytest.mark.parametrize(
    ("relation", "columns"),
    [
        ("core.permission", "code, module"),
        ("core.event_subscriber", "subscriber, ordered::text"),
        ("core.event_subscription", "event_type, subscriber"),
    ],
)
def test_the_lint_reads_the_same_catalogue_as_the_database(db: Database, relation: str, columns: str) -> None:
    """`hk lint routes` پایگاه داده ندارد و SQL را می‌خواند؛ اگر چیزی را نبیند این‌جا قرمز می‌شود."""
    with db.admin() as conn:
        rows = conn.execute(f"SELECT {columns} FROM {relation}".encode()).fetchall()
    assert Counter(catalog_rows(relation)) == Counter((str(a), str(b)) for a, b in rows)


@pytest.mark.inv("INV-ARCH-13")
def test_no_duplicate_resource_paths() -> None:
    for where, app in apps():
        seen: dict[str, set[str]] = defaultdict(set)
        names: Counter[str] = Counter()
        for route, _ in api_routes(app):
            names[route.operation_id or ""] += 1
            for method in route.methods:
                seen[f"{method} {re.sub(r'{[^}]*}', '{}', route.path)}"].add(route.operation_id or "")
        assert not {k: v for k, v in seen.items() if len(v) > 1}, where
        assert not [name for name, count in names.items() if count > 1], where


def test_every_operation_documents_the_problem_answer() -> None:
    for where, app in apps():
        document = app.openapi()
        for path, item in document["paths"].items():
            for operation in item.values():
                answer = operation["responses"]["default"]["content"]
                assert list(answer) == ["application/problem+json"], f"{where} {path}"
        properties = document["components"]["schemas"]["Problem"]["properties"]
        assert {"type", "title", "status", "detail", "code", "retryable"} <= set(properties)
    assert all(400 <= definition.status < 600 for definition in CATALOG.values())


@pytest.mark.db
@pytest.mark.inv("INV-API-07")
def test_lists_sort_by_columns_that_are_never_null(db: Database) -> None:
    """کلید NULL ترتیب ندارد و ردیفش از صفحه‌ها می‌افتد؛ ستون مرتب‌سازی باید در پایگاه داده NOT NULL باشد."""
    lists = dict(declared(KeysetQuery))
    assert lists
    with db.admin() as conn:
        required = {
            (str(schema), str(table), str(column))
            for schema, table, column in conn.execute(
                "SELECT n.nspname, c.relname, a.attname FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid"
                " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE a.attnotnull AND a.attnum > 0"
            )
        }
    for name, query in lists.items():
        for column in [*query.sort.keys.values(), query.sort.id]:
            assert isinstance(column, ColumnClause), f"{name}: sort by a stored column, not by an expression"
            for stored in column.base_columns:  # ستون اجتماع چند جدول، در هر کدام از آن‌ها سنجیده می‌شود
                assert isinstance(stored, ColumnClause), f"{name}: sort by a stored column, not by an expression"
                table = stored.table
                assert isinstance(table, TableClause)
                assert (table.schema, table.name, stored.name) in required, f"{name}: {table}.{stored.name} may be NULL"
