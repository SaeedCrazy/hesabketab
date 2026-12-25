"""مقایسهٔ `DbFn` و جدول‌های اعلام‌شدهٔ ماژول‌ها با کاتالوگ PostgreSQL (برنامهٔ فاز ۱ §۱.۴).

هر تابع فهرست ناهمخوانی‌ها را برمی‌گرداند؛ خالی یعنی درست. آزمون‌ها همهٔ اعلان‌های کد و چند اعلان عمداً نادرست را می‌دهند.
"""

from __future__ import annotations

import importlib
import pkgutil
import re
import typing
from collections.abc import Iterable, Iterator
from dataclasses import fields, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from types import NoneType, UnionType
from typing import Any
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from sqlalchemy import TableClause, types
from sqlalchemy.dialects import postgresql

import hesabketab
from hesabketab.kernel.db.fn import DbFn
from hesabketab.kernel.modules import ModuleSpec
from hesabketab.registry import specs_by_name

INTEGERS = frozenset({"int2", "int4", "int8"})
TEXTS = frozenset({"text", "varchar", "bpchar", "name", "citext"})
JSON = frozenset({"json", "jsonb"})
# ترتیب مهم است: زیرکلاس پیش از کلاس پایه
_SQL_TYPES: tuple[tuple[type[types.TypeEngine[Any]], frozenset[str]], ...] = (
    (types.Uuid, frozenset({"uuid"})),
    (types.Integer, INTEGERS),
    (types.Numeric, frozenset({"numeric"})),
    (types.Boolean, frozenset({"bool"})),
    (types.DateTime, frozenset({"timestamptz"})),
    (types.Date, frozenset({"date"})),
    (types.Time, frozenset({"time"})),
    (types.Interval, frozenset({"interval"})),
    (types.LargeBinary, frozenset({"bytea"})),
    (postgresql.INET, frozenset({"inet"})),
    (types.JSON, JSON),
    (types.Enum, frozenset({"enum"})),  # رشتهٔ ساده با ::VARCHAR فرستاده می‌شود و PostgreSQL آن را در ENUM نمی‌پذیرد
    (types.String, TEXTS),
)
_PYTHON_TYPES: dict[Any, frozenset[str]] = {
    UUID: frozenset({"uuid"}),
    int: INTEGERS,
    bool: frozenset({"bool"}),
    str: TEXTS | {"enum"},
    Decimal: frozenset({"numeric"}),
    date: frozenset({"date"}),
    datetime: frozenset({"timestamptz"}),
    bytes: frozenset({"bytea"}),
    dict: JSON,
    NoneType: frozenset({"void"}),
}
_SERVER_CLOCK = re.compile(r"current_date|current_timestamp|\bnow\(|clock_timestamp|localtimestamp", re.IGNORECASE)
# نوع پایهٔ دامنه‌ها (core.amount ← numeric)
_BASE_TYPE = """
CREATE OR REPLACE FUNCTION pg_temp.base_type(t oid) RETURNS text LANGUAGE sql AS $$
  WITH RECURSIVE up(oid, base) AS (
    SELECT t, (SELECT typbasetype FROM pg_type WHERE oid = t)
    UNION ALL SELECT base, (SELECT typbasetype FROM pg_type p WHERE p.oid = base) FROM up WHERE base <> 0)
  SELECT CASE typcategory WHEN 'A' THEN 'array' WHEN 'E' THEN 'enum' ELSE typname END FROM pg_type
   WHERE oid = (SELECT oid FROM up WHERE base = 0) $$"""
_FUNCTION = """
SELECT p.oid, p.proretset AS returns_set, p.provolatile = 'v' AS volatile, pg_temp.base_type(p.prorettype) AS result,
       (SELECT jsonb_agg(jsonb_build_object('name', a.name, 'mode', COALESCE(p.proargmodes[a.n], 'i'),
                                            'type', pg_temp.base_type(a.type),
                                            'default', pg_get_function_arg_default(p.oid, a.n::int)) ORDER BY a.n)
          FROM unnest(p.proargnames, COALESCE(p.proallargtypes, p.proargtypes::oid[]))
               WITH ORDINALITY AS a(name, type, n)) AS arguments,
       (SELECT jsonb_object_agg(c.attname, pg_temp.base_type(c.atttypid))
          FROM pg_type t JOIN pg_attribute c ON c.attrelid = t.typrelid AND c.attnum > 0 AND NOT c.attisdropped
         WHERE t.oid = p.prorettype) AS composite,
       EXISTS (SELECT 1 FROM unnest(ARRAY['hk_app', 'hk_dispatcher']) AS r(role)
                WHERE has_function_privilege(r.role, p.oid, 'EXECUTE')) AS executable
  FROM pg_proc p WHERE p.pronamespace::regnamespace::text = %s AND p.proname = %s"""


def declared[T](kind: type[T]) -> Iterator[tuple[str, T]]:
    """(مسیر، شیء) همهٔ اعلان‌های سطح ماژول در `hesabketab`، هرکدام یک بار در بستهٔ تعریف‌کننده‌اش."""
    seen: set[int] = set()
    for info in sorted(
        pkgutil.walk_packages(hesabketab.__path__, "hesabketab."), key=lambda i: (-i.name.count("."), i.name)
    ):
        if info.name.endswith(".__main__"):
            continue
        for name, value in vars(importlib.import_module(info.name)).items():
            if isinstance(value, kind) and id(value) not in seen:
                seen.add(id(value))
                yield f"{info.name}.{name}", value


def _schema_of(path: str) -> str | None:
    module = path.split(".")[1]
    spec = specs_by_name().get(module)
    return "core" if module == "kernel" else spec.schema if spec else None


def _sql_type_fits(declared_type: types.TypeEngine[Any], actual: str) -> bool:
    if isinstance(declared_type, types.ARRAY):
        return actual == "array"
    if isinstance(declared_type, types.DateTime) and not declared_type.timezone:
        return False  # زمان بی‌منطقه در طراحی نیست
    return next((actual in names for kind, names in _SQL_TYPES if isinstance(declared_type, kind)), False)


def _python_type_fits(hint: Any, actual: str) -> bool:
    if typing.get_origin(hint) in {typing.Union, UnionType}:
        members = [a for a in typing.get_args(hint) if a is not NoneType]
        return all(_python_type_fits(m, actual) for m in members)
    if typing.get_origin(hint) is typing.Literal:
        return all(_python_type_fits(type(v), actual) for v in typing.get_args(hint))
    origin = typing.get_origin(hint) or hint
    if origin in {list, tuple}:
        return actual == "array" or (origin is list and actual in JSON)
    for python, names in _PYTHON_TYPES.items():
        if origin is python:
            return actual in names
    return isinstance(origin, type) and issubclass(origin, str) and actual in TEXTS  # StrEnum


def _result_problems(fn: DbFn[Any], row: dict[str, Any]) -> Iterator[str]:
    if fn.many and not row["returns_set"]:
        yield "many=True but the function returns one value"
    if not fn.is_row:
        if not _python_type_fits(fn.returns, row["result"]):
            yield f"returns {row['result']}, not {fn.returns.__name__}"
        return
    columns = {a["name"]: a["type"] for a in row["arguments"] or () if a["mode"] in {"o", "b", "t"}}
    columns = columns or row["composite"] or {}
    assert is_dataclass(fn.returns)
    names = {f.name for f in fields(fn.returns)}
    if names != set(columns):
        yield f"result columns are {sorted(columns)}, not {sorted(names)}"
        return
    hints = typing.get_type_hints(fn.returns)
    for name, actual in columns.items():
        if not _python_type_fits(hints[name], actual):
            yield f"result column {name} is {actual}, not {hints[name]}"


def fn_problems(conn: psycopg.Connection[Any], path: str, fn: DbFn[Any]) -> list[str]:
    schema, _, name = fn.name.partition(".")
    conn.execute(_BASE_TYPE)
    with conn.cursor(row_factory=dict_row) as cursor:
        overloads = cursor.execute(_FUNCTION, (schema, name)).fetchall()
    inputs = [{a["name"]: a for a in o["arguments"] or () if a["mode"] in {"i", "b", "v"}} for o in overloads]
    matching = [
        (o, i)
        for o, i in zip(overloads, inputs, strict=True)
        if set(fn.params) <= set(i) and all(a["default"] for n, a in i.items() if n not in fn.params)
    ]
    if len(matching) != 1:
        found = "; ".join(f"({', '.join(i)})" for i in inputs) or "no such function"
        return [f"{path}: {fn.name}({', '.join(fn.params)}) matches {len(matching)} functions; catalog has {found}"]
    row, arguments = matching[0]
    problems = [
        f"parameter {n} is {arguments[n]['type']}, not {t}"
        for n, t in fn.params.items()
        if not _sql_type_fits(t, arguments[n]["type"])
    ]
    problems += [
        f"relies on DEFAULT {a['default']} of {n}: pass the Tehran business date"
        for n, a in arguments.items()
        if n not in fn.params and _SERVER_CLOCK.search(a["default"])
    ]
    problems += _result_problems(fn, row)
    if not row["executable"]:
        problems.append("neither hk_app nor hk_dispatcher may execute it")
    if row["volatile"] and schema != _schema_of(path):
        problems.append(f"changes data of {schema} from another module (INV-ARCH-08)")
    return [f"{path}: {fn.name}: {p}" for p in problems]


def table_problems(conn: psycopg.Connection[Any], path: str, table: TableClause) -> list[str]:
    conn.execute(_BASE_TYPE)
    schema = getattr(table, "schema", None)
    actual = dict(
        conn.execute(
            "SELECT attname, pg_temp.base_type(atttypid) FROM pg_attribute"
            " WHERE attrelid = to_regclass(%s) AND attnum > 0 AND NOT attisdropped",
            (f"{schema}.{table.name}",),
        ).fetchall()
    )
    if not actual:
        return [f"{path}: {schema}.{table.name} does not exist"]
    problems = [f"schema {schema} does not belong to this module"] if schema != _schema_of(path) else []
    for column in table.c:
        if column.name not in actual:
            problems.append(f"column {column.name} does not exist")
        elif not _sql_type_fits(column.type, actual[column.name]):
            problems.append(f"column {column.name} is {actual[column.name]}, not {column.type!r}")
    return [f"{path}: {schema}.{table.name}: {p}" for p in problems]


def permission_problems(conn: psycopg.Connection[Any], specs: Iterable[ModuleSpec]) -> list[str]:
    """هر مجوز و هر سهم قالب نقش در `ModuleSpec`، همان ردیف `core.permission` و `core.role_template_permission` است.
    مجوز حساس از هر دو سو سنجیده می‌شود: نقشی که آن را در پایگاه داده دارد باید در کد هم آمده باشد تا بی‌خبر داده نشود."""
    query = "SELECT code, risk, scope_dimensions, allow_service_account, allow_impersonation_write, description_key"
    catalog = {row[0]: tuple(row[1:]) for row in conn.execute(f"{query} FROM core.permission")}
    granted = set(conn.execute("SELECT template_code, permission_code FROM core.role_template_permission").fetchall())
    problems = []
    for spec in specs:
        for p in spec.permissions:
            declared_row = (
                p.risk, sorted(p.scope_dimensions), p.allow_service_account, p.allow_impersonation_write, p.title_key
            )  # fmt: skip
            row = catalog.get(p.code)
            if row is None:
                problems.append(f"{spec.name}: {p.code} is not in core.permission")
            elif (row[0], sorted(row[1]), *row[2:]) != declared_row:
                problems.append(f"{spec.name}: {p.code} is {declared_row}, core.permission has {row}")
        for template, codes in spec.role_template_grants.items():
            problems += [
                f"{spec.name}: role template {template} has no {code}"
                for code in codes
                if (template, code) not in granted
            ]
        problems += [
            f"{spec.name}: role template {template} has {p.code}, which is not declared"
            for p in spec.permissions
            if p.risk == "critical"
            for template, code in sorted(granted)
            if code == p.code and code not in spec.role_template_grants.get(template, ())
        ]
    return problems
