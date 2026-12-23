"""زمینهٔ تراکنش و savepoint فقط در `kernel/db/uow.py` ساخته می‌شود و هر GUC در رجیستری R-GUC است (INV-ARCH-05،
INV-ARCH-06؛ `hk lint gucs`)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from tests.support.source import PACKAGE, Source, sources
from typer.testing import CliRunner

from hesabketab.cli import app
from hesabketab.kernel.db.guc import UOW_ONLY_GUCS
from hesabketab.kernel.db.guc_lint import SQL_SETTERS, declared_gucs, python_problems, sql_problems
from hesabketab.kernel.db.sqlfiles import design_sql_dir
from hesabketab.registry import load_specs

UOW = "kernel/db/uow.py"


def callers(name: str) -> set[str]:
    return {source.name for source in sources() if any(source.calls(name))}


@pytest.mark.inv("INV-ARCH-05")
def test_only_the_unit_of_work_builds_sessions() -> None:
    assert callers("AsyncSession") | callers("async_sessionmaker") == {UOW}


@pytest.mark.inv("INV-ARCH-05")
def test_only_the_unit_of_work_opens_savepoints() -> None:
    """`uow.savepoint()` رویداد و ممیزی بخش برگشته را هم دور می‌ریزد؛ `begin_nested` خام آن‌ها را می‌نویسد (RV-ARCH-15)."""
    assert callers("begin_nested") == {UOW}


@pytest.mark.parametrize("call", ["uow.session.begin_nested()", "session.begin_nested()", "begin_nested()"])
def test_a_planted_savepoint_is_found(call: str) -> None:
    planted = Source(
        PACKAGE / "ledger" / "domain" / "x.py", f"async def f(uow, session):\n    async with {call}:\n        pass\n"
    )
    assert len(list(planted.calls("begin_nested"))) == 1


@pytest.mark.inv("INV-ARCH-06")
def test_every_guc_is_registered_and_set_by_its_owner() -> None:
    result = CliRunner().invoke(app, ["lint", "gucs"])
    assert result.exit_code == 0, result.output
    # migrate اتصال مدیریتی خودش را دارد، نه اتصال مشترک PgBouncer؛ آن هم زمینهٔ مستأجر نمی‌سازد
    assert "app.tenant_id" not in (PACKAGE / "kernel/db/migrate.py").read_text(encoding="utf-8")


def test_the_registry_is_the_table_of_the_core_design() -> None:
    """ستون نخست جدول «رجیستری GUC» ۰۲ §۵.۱۸ همان نام‌هایی است که کد می‌شناسد."""
    section = (design_sql_dir().parent / "02-core-platform.md").read_text(encoding="utf-8").split("**رجیستری GUC", 1)[1]
    table = section.split("\n\n", 2)[1]
    documented = {
        name for line in table.splitlines()[2:] for name in re.findall(r"`((?:app|hk)\.\w+)`", line.split("|")[1])
    }
    assert documented == {name for name in declared_gucs(load_specs()) if "." in name}


def test_sql_setters_are_still_there() -> None:
    """فهرست مجازهای SQL کهنه نمی‌ماند: هر تابعش واقعاً همان GUC را می‌گذارد."""
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(design_sql_dir().glob("*.sql")))
    unregistered = sql_problems("all.sql", text, set())
    assert len(unregistered) == sum(1 for p in unregistered if any(f": {guc} is not" in p for guc in SQL_SETTERS))
    for guc, routines in SQL_SETTERS.items():
        for routine in routines:
            definition = text[text.index(f"FUNCTION {routine}(") :]
            assert guc in definition[: definition.index("$$;")], routine


GUCS = declared_gucs(load_specs())
ROUTINE = "CREATE OR REPLACE FUNCTION {name}() RETURNS void\nLANGUAGE plpgsql{option} AS $$\nBEGIN\n  {body}\nEND $$;\n"


X = "core.x"
OTHER = "assistant.other"
DESIRED = "core.apply_desired_state"


def routine(name: str, body: str = "NULL;", option: str = "") -> str:
    return ROUTINE.format(name=name, body=body, option=option)


@pytest.mark.parametrize(
    ("sql", "problem"),
    [
        (
            routine(X, "PERFORM set_config('hk.new_probe', 'on', true);"),
            "x.sql:4: hk.new_probe is not",
        ),
        (routine(X, "PERFORM set_config('hk.redenomination', 'on', true);"), "may not be set by core.x"),
        (routine(X, "PERFORM set_config(v_name, 'on', true);"), "must be a literal"),
        (
            routine(X, "PERFORM Set_Config ( 'app.tenant_id' , v, true);"),
            "app.tenant_id may not be set by core.x",
        ),
        (routine(X, "SET LOCAL app.tenant_id = 'x';"), "app.tenant_id may not be set by core.x"),
        (routine(X, "EXECUTE 'SET LOCAL app.tenant_id = ''x''';"), "app.tenant_id may not be set by core.x"),
        (routine(X, "EXECUTE format('SET hk.new = %L', v);"), "hk.new is not a registered"),
        (routine(X, "RESET app.user_id;"), "app.user_id may not be set by core.x"),
        (routine(X, option=" SET hk.assistant_system = 'erasure'"), "may not be set by core.x"),
        (
            routine(OTHER, option="\nSET hk.assistant_system TO 'erasure'"),
            "may not be set by assistant.other",
        ),
        ("SELECT set_config('app.system_role_sync', 'on', false);", "may not be set by a top-level statement"),
        ("ALTER ROLE hk_app SET app.tenant_id = 'x';", "app.tenant_id may not be set by a top-level statement"),
        ('SET "app"."tenant_id" = \'x\';', "app.tenant_id may not be set by a top-level statement"),
        ("SELECT 1; /* a /* nested */ b */ SET app.tenant_id = 'x';", "app.tenant_id may not be set"),
        (
            routine(DESIRED) + "SELECT set_config('hk.tenant_write_scope', 'x', true);",
            "a top-level statement",
        ),
    ],
)
def test_a_planted_setting_in_sql_is_found(sql: str, problem: str) -> None:
    (found,) = sql_problems("x.sql", sql, GUCS)
    assert problem in found


@pytest.mark.parametrize(
    "sql",
    [
        routine("core.apply_desired_state", "PERFORM set_config('hk.tenant_write_scope', 'desired_state', true);"),
        routine("core.provision_tenant", "PERFORM set_config('app.system_role_sync', 'on', true);"),
        routine("assistant.purge_threads", option=" SET hk.assistant_system = 'retention' SET search_path = core"),
        routine(X, "PERFORM core.raise_hk('HK_X', 'set app.tenant_id to the tenant'); -- SET app.user_id = 1"),
        "UPDATE core.x SET a = 1; -- set_config('app.tenant_id')\n/* SET app.tenant_id = 1 */ SET search_path = core;",
        "SELECT current_setting('app.tenant_id', true); ALTER ROLE hk_app SET statement_timeout = '30s';",
    ],
)
def test_allowed_sql_passes(sql: str) -> None:
    assert sql_problems("x.sql", sql, GUCS) == []


@pytest.mark.parametrize(
    ("name", "code", "problems"),
    [
        ("ledger/domain/x.py", "X = \"SELECT set_config('app.tenant_id', :t, true)\"", 1),
        ("ledger/domain/x.py", 'X = "SET search_path = core"', 1),
        ("ledger/domain/x.py", 'X = "SET TRANSACTION READ ONLY"', 0),
        ("ledger/domain/x.py", 'X = "UPDATE t SET a = 1"', 0),
        ("ledger/domain/x.py", 'await uow.set_registered_guc("hk.redenomination", "on")', 0),
        ("catalog/domain/x.py", 'await uow.set_registered_guc("hk.redenomination", "on")', 1),
        ("ledger/domain/x.py", 'await uow.set_registered_guc("app.tenant_id", "x")', 1),
        ("ledger/domain/x.py", "await uow.set_registered_guc(name, value)", 1),
        (UOW, "X = \"SELECT set_config('app.tenant_id', :t, true)\"", 0),
        (UOW, "X = \"SELECT set_config('hk.redenomination', :t, true)\"", 1),
        ("kernel/db/migrate.py", "X = \"SELECT set_config('app.tenant_id', :t, true)\"", 1),
    ],
)
def test_a_planted_setting_in_python_is_found(name: str, code: str, problems: int) -> None:
    text = f"async def f(uow, name, value):\n    {code}\n"
    assert len(python_problems(Path("/p"), Path("/p") / name, text, GUCS)) == problems


def test_no_module_declares_a_kernel_guc() -> None:
    assert not {guc.name for spec in load_specs() for guc in spec.gucs} & UOW_ONLY_GUCS
