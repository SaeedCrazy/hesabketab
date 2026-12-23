"""قواعد migration (۰۱ §۵-۱۴-۱؛ INV-OPS-06): یک head، نام و فرادادهٔ هر revision، و کارهای مجاز هر فاز روی SQL آفلاین.

ایمنی قفل (ایندکس CONCURRENTLY، `NOT VALID`، پیش‌فرض volatile) را squawk روی همان SQL می‌سنجد (job `migrations-lint`)؛
این‌جا فقط چیزی است که squawk نمی‌داند: فاز، فراداده و الگوی «گسترش فهرست CHECK». revision پایه (بی `down_revision`) نصب
تازه است و قاعدهٔ فاز ندارد، ولی فهرست‌های CHECK آن خوانده می‌شود تا گسترش بعدی شناخته شود.
"""

from __future__ import annotations

import io
import re
from collections.abc import Collection, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from alembic import command
from alembic.script import ScriptDirectory

from hesabketab.kernel.db.meta import MigrationMeta
from hesabketab.kernel.db.migrate import alembic_config
from hesabketab.kernel.modules import Plane

__all__ = ["Revision", "lint_revisions", "load_revisions", "statements"]

_FILE_RE = re.compile(r"(?P<revision>\d{12})_(?P<rest>[a-z][a-z0-9_]*)\.py")
_TOKEN_RE = re.compile(
    r"(?P<comment>--[^\n]*|/\*.*?\*/)|(?P<body>(?P<tag>\$\w*\$).*?(?P=tag))"
    r"|\b[eE]'(?:[^'\\]|\\.|'')*'|'(?:[^']|'')*'|\"[^\"]*\"|(?P<end>;)",
    re.DOTALL,
)
_TABLE = r"(?:ONLY )?(?P<table>[a-z_][\w.]*)"
_CREATE_TABLE = re.compile(rf"CREATE TABLE (?:IF NOT EXISTS )?{_TABLE}", re.IGNORECASE)
_INLINE_LIST = re.compile(r"CHECK \((?P<column>\w+) IN \((?P<values>[^()]*)\)\)", re.IGNORECASE)
_ALTER_TABLE = re.compile(rf"ALTER TABLE (?:IF EXISTS )?{_TABLE} (?P<actions>.*)", re.IGNORECASE)
_ADD_CONSTRAINT = re.compile(r"ADD CONSTRAINT (?P<name>\w+) (?P<definition>.*)", re.IGNORECASE)
_NOT_NULL_CHECK = re.compile(r"CHECK \(\(?(?P<column>\w+) IS NOT NULL\)?\)", re.IGNORECASE)
_VALIDATE = re.compile(r"VALIDATE CONSTRAINT (?P<name>\w+)", re.IGNORECASE)
_DROP_CONSTRAINT = re.compile(r"DROP CONSTRAINT (?:IF EXISTS )?(?P<name>\w+)", re.IGNORECASE)
_SET_NOT_NULL = re.compile(r"ALTER (?:COLUMN )?(?P<column>\w+) SET NOT NULL", re.IGNORECASE)
_DROP_OBJECT = re.compile(
    r"DROP (?P<kind>INDEX|POLICY|TRIGGER)(?: CONCURRENTLY)?(?: IF EXISTS)? (?P<name>[\w.]+)", re.IGNORECASE
)
_ENUM_ADD = re.compile(r"ALTER TYPE (?P<type>[\w.]+) ADD VALUE", re.IGNORECASE)
_LITERAL = re.compile(r"'(?:[^']|'')*'")
_EXTENDABLE_ENUMS = frozenset({"core.amount_unit"})
_VERSION_RE = re.compile(r"(\d{4})\.(\d{1,2})\.(\d+)")


@dataclass(frozen=True, slots=True)
class Revision:
    plane: Plane
    revision: str
    down_revision: str | None
    filename: str
    meta: object  # hk_meta فایل؛ نبود یا نوع نادرستش خودش نقض است
    sql: str


@dataclass(slots=True)
class _Known:
    """قیدهایی که revisionهای پیشین و همین revision ساخته‌اند؛ کلید: (جدول، نام قید)."""

    lists: dict[tuple[str, str], tuple[str, frozenset[str]]] = field(default_factory=dict)
    not_null: dict[tuple[str, str], str] = field(default_factory=dict)
    proven: set[tuple[str, str]] = field(default_factory=set)  # (جدول، ستون) با CHECK تأییدشده


def load_revisions(plane: Plane) -> tuple[list[Revision], tuple[str, ...]]:
    """revisionهای یک زنجیره از پایه به head، با SQL آفلاین هرکدام؛ و headها."""
    script = ScriptDirectory.from_config(alembic_config(plane))
    found: list[Revision] = []
    for item in reversed(list(script.walk_revisions())):
        down = item.down_revision
        if down is not None and not isinstance(down, str):
            raise ValueError(f"{item.path}: merge revisions are not allowed (one linear chain)")
        config = alembic_config(plane)
        config.output_buffer = io.StringIO()
        command.upgrade(config, f"{down or 'base'}:{item.revision}", sql=True)
        found.append(
            Revision(
                plane=plane,
                revision=item.revision,
                down_revision=down,
                filename=Path(item.path).name,
                meta=getattr(item.module, "hk_meta", None),
                sql=config.output_buffer.getvalue(),
            )
        )
    return found, tuple(script.get_heads())


def statements(sql: str) -> Iterator[str]:
    """دستورهای SQL با فاصلهٔ یکدست، بی توضیح؛ بدنهٔ `$$…$$` به `$$` کوتاه می‌شود (بدنهٔ تابع DDL این فایل نیست)."""
    parts: list[str] = []
    position = 0

    def flush() -> str:
        text = " ".join("".join(parts).split())
        parts.clear()
        return text

    for token in _TOKEN_RE.finditer(sql):
        parts.append(sql[position : token.start()])
        position = token.end()
        if token["end"]:
            if text := flush():
                yield text
        elif token["comment"]:
            parts.append(" ")
        else:
            parts.append("$$" if token["body"] else token[0])
    parts.append(sql[position:])
    if text := flush():
        yield text


def _values(text: str) -> frozenset[str]:
    return frozenset(_LITERAL.findall(text))


def _learn_table(statement: str, known: _Known) -> str | None:
    """فهرست‌های CHECK درون CREATE TABLE با نامی که PostgreSQL به قید می‌دهد (`<table>_<column>_check`)."""
    created = _CREATE_TABLE.match(statement)
    if created is None:
        return None
    table = created["table"].lower()
    found = [(m["column"].lower(), _values(m["values"])) for m in _INLINE_LIST.finditer(statement)]
    columns = [column for column, _ in found]
    for column, values in found:
        if columns.count(column) == 1:
            known.lists[table, f"{table.rpartition('.')[2]}_{column}_check"] = (column, values)
    return table


def _split_actions(actions: str) -> list[str]:
    parts, depth, start = [], 0, 0
    masked = _LITERAL.sub(lambda m: "x" * len(m[0]), actions)
    for index, char in enumerate(masked):
        depth += (char == "(") - (char == ")")
        if char == "," and depth == 0:
            parts.append(actions[start:index].strip())
            start = index + 1
    return [*parts, actions[start:].strip()]


def _add_constraint(table: str, action: re.Match[str], fresh: bool, known: _Known) -> str | None:
    name, definition = action["name"].lower(), action["definition"]
    if listed := _INLINE_LIST.match(definition):
        known.lists[table, name] = (listed["column"].lower(), _values(listed["values"]))
    if required := _NOT_NULL_CHECK.match(definition):
        known.not_null[table, name] = required["column"].lower()
    if definition.upper().startswith("PRIMARY KEY") and not fresh:
        return f"changes the primary key of {table}"
    return None


def _drop_constraint(table: str, name: str, known: _Known) -> str | None:
    """حذف CHECK فهرستی فقط وقتی مجاز است که قید دیگری روی همان ستون با ابرمجموعهٔ همان مقدارها هست (گسترش)."""
    old = known.lists.pop((table, name), None)
    if old is not None:
        column, values = old
        for (other_table, _), (other_column, other_values) in known.lists.items():
            if (other_table, other_column) == (table, column) and other_values >= values:
                return None
    return f"drops constraint {name} of {table} without a wider CHECK list on the same column"


def _alter(  # noqa: PLR0911 — یک شاخه برای هر قاعدهٔ §۵-۱۴
    table: str, action: str, fresh: bool, phase: str, known: _Known
) -> str | None:
    upper = action.upper()
    if added := _ADD_CONSTRAINT.match(action):
        return _add_constraint(table, added, fresh, known)
    if validated := _VALIDATE.match(action):
        column = known.not_null.get((table, validated["name"].lower()))
        if column is not None:
            known.proven.add((table, column))
        return None if phase != "expand" else f"validates {validated['name']}: VALIDATE belongs to a data migration"
    if dropped := _DROP_CONSTRAINT.match(action):
        return _drop_constraint(table, dropped["name"].lower(), known)
    if required := _SET_NOT_NULL.match(action):
        if fresh or (table, required["column"].lower()) in known.proven:
            return None
        return f"sets NOT NULL on {table}.{required['column']} without a validated CHECK"
    if upper.startswith("DROP "):
        return f"drops from {table}: {action}"
    if upper.startswith("RENAME "):
        return f"renames in {table}: {action}"
    if re.match(r"ALTER (?:COLUMN )?\w+ (?:SET DATA )?TYPE ", upper):
        return f"changes a column type of {table}: {action}"
    if upper.startswith("ADD PRIMARY KEY") and not fresh:
        return f"changes the primary key of {table}"
    return None


def _other(  # noqa: PLR0911 — یک شاخه برای هر قاعدهٔ §۵-۱۴
    statement: str, recreated: Collection[tuple[str, str]], meta: MigrationMeta
) -> str | None:
    """دستورهای بیرون از ALTER TABLE."""
    upper = statement.upper()
    if dropped := _DROP_OBJECT.match(statement):
        if (dropped["kind"].upper(), dropped["name"].lower().rpartition(".")[2]) in recreated:
            return None
        return f"drops: {statement[:120]}"
    if upper.startswith("DROP "):
        return f"drops: {statement[:120]}"
    if re.match(r"ALTER .* RENAME ", upper):
        return f"renames: {statement[:120]}"
    if re.match(r"CREATE TYPE .* AS ENUM", upper):
        return "creates an ENUM type; use CHECK (x IN (...))"
    if (extended := _ENUM_ADD.match(statement)) and extended["type"].lower() not in _EXTENDABLE_ENUMS:
        return f"extends ENUM {extended['type']}"
    if re.match(r"CREATE (?:OR REPLACE )?VIEW ", upper) and "SECURITY_INVOKER" not in upper:
        return "creates a view without security_invoker"
    if upper.startswith("CREATE MATERIALIZED VIEW"):
        return "creates a materialized view"
    if re.match(r"(?:CREATE (?:UNIQUE )?|DROP )INDEX CONCURRENTLY", upper):
        if meta.transactional:
            return "uses CONCURRENTLY but hk_meta.transactional is True"
        if not re.match(r"\w+ (?:UNIQUE )?INDEX CONCURRENTLY IF (?:NOT )?EXISTS ", upper):
            # این revision تکه‌تکه commit می‌شود؛ تکرارش پس از شکست میانهٔ راه نباید به ایندکس ساخته‌شده بخورد
            return "uses CONCURRENTLY without IF [NOT] EXISTS, so it cannot be run again after a failure"
    return None


_CREATED_OBJECT = re.compile(
    r"CREATE (?:OR REPLACE )?(?:UNIQUE )?(?:CONSTRAINT )?(?P<kind>INDEX|POLICY|TRIGGER)(?: CONCURRENTLY)?"
    r"(?: IF NOT EXISTS)? (?P<name>\w+)",
    re.IGNORECASE,
)


def _phase_problems(item: Revision, meta: MigrationMeta, known: _Known) -> Iterator[str]:
    script = list(statements(item.sql))
    created = {(m["kind"].upper(), m["name"].lower()) for s in script if (m := _CREATED_OBJECT.match(s))}
    fresh: set[str] = set()
    for statement in script:
        if table := _learn_table(statement, known):
            fresh.add(table)
            continue
        problems: Iterable[str | None]
        if altered := _ALTER_TABLE.match(statement):
            table = altered["table"].lower()
            problems = [_alter(table, a, table in fresh, meta.phase, known) for a in _split_actions(altered["actions"])]
        else:
            problems = [_other(statement, created, meta)]
        # contract دقیقاً برای همین حذف‌ها و تغییرهاست؛ شناختن قیدها بالا به هر حال انجام می‌شود
        if meta.phase != "contract":
            yield from (p for p in problems if p)


def _version(text: str) -> tuple[int, int, int] | None:
    match = _VERSION_RE.fullmatch(text)
    return (int(match[1]), int(match[2]), int(match[3])) if match else None


def _meta_problems(item: Revision, modules: Collection[str], oldest_supported: str | None) -> Iterator[str]:
    name = _FILE_RE.fullmatch(item.filename)
    if name is None or name["revision"] != item.revision:
        yield "file name must be YYYYMMDDHHMM_<module>_<slug>.py with the revision id as prefix"
    meta = item.meta
    if not isinstance(meta, MigrationMeta):
        yield "hk_meta = MigrationMeta(...) is missing"
        return
    if meta.module not in modules:
        yield f"unknown module {meta.module!r}"
    elif name is not None and not name["rest"].startswith(f"{meta.module}_"):
        yield f"file name does not start with the module {meta.module!r}"
    if meta.contract_floor is not None:
        floor, oldest = _version(meta.contract_floor), _version(oldest_supported or "")
        if floor is None:
            yield f"contract_floor {meta.contract_floor!r} is not YYYY.M.P"
        elif oldest is None:
            yield "contract migrations need the oldest supported on-prem version (deploy/support-matrix.toml)"
        elif floor > oldest:
            yield f"contract_floor {meta.contract_floor} is newer than the oldest supported version {oldest_supported}"


def lint_revisions(
    revisions: Sequence[Revision], heads: Sequence[str], *, modules: Collection[str], oldest_supported: str | None
) -> list[str]:
    """فهرست نقض‌ها؛ خالی یعنی سالم. `revisions` از پایه به head مرتب است."""
    problems: list[str] = []
    if len(heads) != 1:
        problems.append(f"exactly one head is required, found {sorted(heads)}")
    known = _Known()
    for item in revisions:
        found = list(_meta_problems(item, modules, oldest_supported))
        if item.down_revision is None:
            for statement in statements(item.sql):
                _learn_table(statement, known)
        elif isinstance(item.meta, MigrationMeta):
            found += [f"{item.meta.phase} migration {p}" for p in _phase_problems(item, item.meta, known)]
        problems += [f"{item.plane}/{item.filename}: {p}" for p in found]
    return problems
