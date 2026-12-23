"""قواعد migration (INV-OPS-06، ۰۱ §۵-۱۴-۱): زنجیرهٔ واقعی سالم است و هر نقض ساختگی پیدا می‌شود."""

from __future__ import annotations

from dataclasses import replace

import pytest

from hesabketab.kernel.db.meta import MigrationMeta
from hesabketab.kernel.db.migration_lint import Revision, lint_revisions, load_revisions, statements
from hesabketab.kernel.modules import Plane
from hesabketab.registry import load_specs

EXPAND = MigrationMeta(module="core", phase="expand", online_safe=True)
DATA = MigrationMeta(module="core", phase="data", online_safe=True)
CONTRACT = MigrationMeta(module="core", phase="contract", online_safe=False, contract_floor="2027.1.0")
CONCURRENT = replace(EXPAND, transactional=False)
MODULES = frozenset({"core", "ledger"})
BASE_SQL = """
CREATE TABLE core.job (id uuid PRIMARY KEY, status text NOT NULL CHECK (status IN ('queued','done')), note text);
"""


def revision(sql: str, meta: object = EXPAND, *, number: int = 1, filename: str | None = None) -> Revision:
    name = f"20270101000{number}"
    return Revision(
        plane=Plane.DATA,
        revision=name,
        down_revision=None if number == 0 else f"20270101000{number - 1}",
        filename=filename or f"{name}_core_change.py",
        meta=meta,
        sql=sql,
    )


def lint(*later: Revision, oldest: str | None = "2027.3.0") -> list[str]:
    chain = [revision(BASE_SQL, number=0), *later]
    return lint_revisions(chain, [chain[-1].revision], modules=MODULES, oldest_supported=oldest)


@pytest.mark.inv("INV-OPS-06")
@pytest.mark.parametrize("plane", list(Plane))
def test_phases_and_single_head(plane: Plane) -> None:
    revisions, heads = load_revisions(plane)
    assert revisions
    assert revisions[0].down_revision is None
    assert "CREATE TABLE" in revisions[0].sql
    assert lint_revisions(revisions, heads, modules={s.name for s in load_specs()}, oldest_supported=None) == []


@pytest.mark.inv("INV-OPS-06")
def test_two_heads_are_reported() -> None:
    chain = [revision(BASE_SQL, number=0)]
    problems = lint_revisions(chain, ["b", "a"], modules=MODULES, oldest_supported=None)
    assert problems == ["exactly one head is required, found ['a', 'b']"]


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE core.extra (id uuid PRIMARY KEY); ALTER TABLE core.extra ADD PRIMARY KEY (id);",
        "ALTER TABLE core.job ADD COLUMN priority smallint;",
        "ALTER TABLE core.job ADD CONSTRAINT job_note_check CHECK (note <> '') NOT VALID;",
        "CREATE OR REPLACE FUNCTION core.f() RETURNS void LANGUAGE sql AS $$ DROP TABLE core.job; $$;",
        "CREATE VIEW core.job_view WITH (security_invoker = true) AS SELECT id FROM core.job;",
        "DROP TRIGGER IF EXISTS t ON core.job; CREATE TRIGGER t AFTER INSERT ON core.job EXECUTE FUNCTION core.f();",
        "DROP POLICY p ON core.job; CREATE POLICY p ON core.job USING (true);",
        "ALTER TYPE core.amount_unit ADD VALUE 'IRR_NEW';",
        "-- DROP TABLE core.job;\n/* ALTER TABLE core.job DROP COLUMN note; */ SELECT 1;",
        "INSERT INTO core.job (note) VALUES ('; DROP TABLE core.job;'), (E'it\\'s; DROP TABLE x');",
        # گسترش فهرست: قید پهن‌تر پیش از حذف قید قدیم
        "ALTER TABLE core.job ADD CONSTRAINT job_status_v2 CHECK (status IN ('queued','done','dead')) NOT VALID;"
        "ALTER TABLE core.job DROP CONSTRAINT job_status_check;",
    ],
)
def test_expand_allows(sql: str) -> None:
    assert lint(revision(sql)) == []


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("DROP TABLE core.job;", "drops: DROP TABLE core.job"),
        ("ALTER TABLE core.job DROP COLUMN note;", "drops from core.job: DROP COLUMN note"),
        ("ALTER TABLE core.job ADD COLUMN a int, DROP COLUMN note;", "drops from core.job: DROP COLUMN note"),
        ("ALTER TABLE ONLY core.job RENAME COLUMN note TO remark;", "renames in core.job"),
        ("ALTER INDEX core.job_pkey RENAME TO job_key;", "renames: ALTER INDEX"),
        ("ALTER TABLE core.job ALTER COLUMN note TYPE varchar(10);", "changes a column type of core.job"),
        ("ALTER TABLE core.job ALTER note SET DATA TYPE varchar(10);", "changes a column type of core.job"),
        ("ALTER TABLE core.job ALTER COLUMN note SET NOT NULL;", "without a validated CHECK"),
        ("ALTER TABLE core.job ADD PRIMARY KEY (note);", "changes the primary key of core.job"),
        ("ALTER TABLE core.job ADD CONSTRAINT pk PRIMARY KEY (note);", "changes the primary key of core.job"),
        ("ALTER TABLE core.job VALIDATE CONSTRAINT job_note_check;", "VALIDATE belongs to a data migration"),
        ("ALTER TABLE core.job DROP CONSTRAINT job_status_check;", "without a wider CHECK list"),
        (
            "ALTER TABLE core.job ADD CONSTRAINT v2 CHECK (status IN ('queued'));"
            "ALTER TABLE core.job DROP CONSTRAINT job_status_check;",
            "without a wider CHECK list",
        ),
        ("DROP INDEX core.job_idx;", "drops: DROP INDEX core.job_idx"),
        ("DROP TRIGGER trg ON core.job;", "drops: DROP TRIGGER trg"),
        ("CREATE TYPE core.colour AS ENUM ('red');", "creates an ENUM type"),
        ("ALTER TYPE core.colour ADD VALUE 'blue';", "extends ENUM core.colour"),
        ("CREATE VIEW core.v AS SELECT 1;", "creates a view without security_invoker"),
        ("CREATE MATERIALIZED VIEW core.m AS SELECT 1;", "creates a materialized view"),
        ("CREATE INDEX CONCURRENTLY job_note_idx ON core.job (note);", "transactional is True"),
    ],
)
def test_expand_refuses(sql: str, message: str) -> None:
    (problem,) = lint(revision(sql))
    assert problem.startswith("data/202701010001_core_change.py: expand migration ")
    assert message in problem


def test_not_null_needs_a_check_validated_in_an_earlier_phase() -> None:
    add = revision("ALTER TABLE core.job ADD CONSTRAINT job_note_nn CHECK (note IS NOT NULL) NOT VALID;")
    validate = revision("ALTER TABLE core.job VALIDATE CONSTRAINT job_note_nn;", DATA, number=2)
    require = revision("ALTER TABLE core.job ALTER COLUMN note SET NOT NULL;", number=3)
    assert lint(add, validate, require) == []
    assert len(lint(add, replace(require, revision="202701010002", filename="202701010002_core_x.py"))) == 1


def test_contract_may_drop_but_only_above_its_floor() -> None:
    drop = revision("ALTER TABLE core.job DROP COLUMN note;", CONTRACT)
    assert lint(drop) == []
    assert lint(drop, oldest="2026.12.9") == [
        "data/202701010001_core_change.py: contract_floor 2027.1.0 is newer than the oldest supported version 2026.12.9"
    ]
    assert "need the oldest supported on-prem version" in lint(drop, oldest=None)[0]
    odd = revision("SELECT 1;", replace(CONTRACT, contract_floor="soon"))
    assert "is not YYYY.M.P" in lint(odd)[0]


@pytest.mark.parametrize("phase", ["expand", "contract"])
def test_contract_floor_belongs_to_contract_only(phase: str) -> None:
    floor = "2027.1.0" if phase == "expand" else None
    with pytest.raises(ValueError, match="contract_floor"):
        MigrationMeta(module="core", phase=phase, online_safe=True, contract_floor=floor)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("filename", "meta", "message"),
    [
        ("change.py", EXPAND, "file name must be"),
        ("202701010009_core_x.py", EXPAND, "file name must be"),
        (None, None, "hk_meta = MigrationMeta(...) is missing"),
        (None, replace(EXPAND, module="nowhere"), "unknown module 'nowhere'"),
        (None, replace(EXPAND, module="ledger"), "does not start with the module 'ledger'"),
    ],
)
def test_names_and_metadata(filename: str | None, meta: object, message: str) -> None:
    (problem,) = lint(revision("SELECT 1;", meta, filename=filename))
    assert message in problem


def test_concurrent_index_in_its_own_migration() -> None:
    create = "CREATE INDEX CONCURRENTLY IF NOT EXISTS job_note_idx ON core.job (note);"
    assert lint(revision(create, CONCURRENT)) == []
    assert lint(revision(f"DROP INDEX CONCURRENTLY IF EXISTS core.job_note_idx; {create}", CONCURRENT)) == []


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE INDEX CONCURRENTLY job_note_idx ON core.job (note);",
        "CREATE UNIQUE INDEX CONCURRENTLY job_note_idx ON core.job (note);",
    ],
)
def test_a_concurrent_index_must_survive_a_second_run(sql: str) -> None:
    (problem,) = lint(revision(sql, CONCURRENT))
    assert "cannot be run again after a failure" in problem


def test_statements_ignore_text_and_function_bodies() -> None:
    sql = "SELECT ';' ; -- ;\nDO $x$ BEGIN; END $x$; SELECT \"a;b\"\n  ,  1"
    assert list(statements(sql)) == ["SELECT ';'", "DO $$", 'SELECT "a;b" , 1']
