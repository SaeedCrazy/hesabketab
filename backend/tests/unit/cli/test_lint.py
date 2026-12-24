"""دروازه‌های `hk lint`، `hk codegen` و `hk migrations lint`: سبز روی مخزن و قرمز روی نقض ساختگی (job `arch-py`)."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from hesabketab import registry
from hesabketab.cli import EXIT_CONFIG, _source, app, codegen, lint
from hesabketab.kernel.db import migration_lint
from hesabketab.kernel.http import error_catalog
from hesabketab.kernel.modules import ModuleSpecError
from hesabketab.registry import load_specs


def hk(*argv: str) -> Result:
    return CliRunner().invoke(app, list(argv))


def test_gates_are_green_on_the_repository() -> None:
    for argv in (["lint", "errors"], ["lint", "modules"], ["lint", "invariants"], ["migrations", "lint"]):
        result = hk(*argv)
        assert result.exit_code == 0, f"{argv}: {result.output}"


def test_generated_files_are_current() -> None:
    result = hk("codegen", "all", "--check")
    assert result.exit_code == 0, result.output


def test_unknown_generator() -> None:
    result = hk("codegen", "nothing")
    assert result.exit_code == EXIT_CONFIG
    assert "unknown generator 'nothing'; known: all, api-client, errors" in result.output


def test_stale_file_fails_only_with_check(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = SimpleNamespace(generators=lambda: {"demo": Path()}, run=lambda _, check: [Path("/repo/a.py")])
    monkeypatch.setattr(codegen, "load_tool", lambda _: engine)
    monkeypatch.setattr(codegen, "repo_root", lambda: Path("/repo"))
    assert (hk("codegen", "demo").exit_code, hk("codegen", "demo", "--check").exit_code) == (0, 1)
    assert "stale: a.py" in hk("codegen", "demo", "--check").output


def test_a_catalogue_violation_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    real = error_catalog.load_defs
    monkeypatch.setattr(error_catalog, "load_defs", lambda root: real(root)[1:])
    result = hk("lint", "errors")
    assert result.exit_code == 1

    def broken(_: Path) -> Any:
        raise error_catalog.ErrorCatalogError("errors.yaml: broken")

    monkeypatch.setattr(error_catalog, "load_defs", broken)
    result = hk("lint", "errors")
    assert (result.exit_code, result.output) == (1, "errors.yaml: broken\n")


def test_removing_a_released_code_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    released = json.loads((_source.repo_root() / "tools/codegen/errors_released.json").read_text(encoding="utf-8"))
    gone = "core.auth.unauthenticated"
    assert gone in released
    real = error_catalog.load_defs
    monkeypatch.setattr(error_catalog, "load_defs", lambda root: [d for d in real(root) if d.code != gone])
    result = hk("lint", "errors")
    assert result.exit_code == 1
    assert gone in result.output


def test_module_declarations_must_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    specs = {s.name: s for s in load_specs()}
    bad = replace(
        specs["ledger"],
        routers=("hesabketab.ledger.http.nowhere:router",),
        import_hook="hesabketab.ledger.api:nothing",
        publishes=frozenset({"ledger.journal.imagined"}),
    )
    monkeypatch.setattr(registry, "load_specs", lambda: (bad,))
    result = hk("lint", "modules")
    assert result.exit_code == 1
    assert "ledger: hesabketab.ledger.http.nowhere:router does not resolve" in result.output
    assert "ledger: hesabketab.ledger.api:nothing does not resolve" in result.output
    assert "event ledger.journal.imagined has no schema in contracts.events.ledger" in result.output

    def cycle() -> Any:
        raise ModuleSpecError("dependency cycle: a -> b -> a")

    monkeypatch.setattr(registry, "load_specs", cycle)
    assert "module spec violation: dependency cycle" in hk("lint", "modules").output


def test_invariant_report(monkeypatch: pytest.MonkeyPatch) -> None:
    """گزارش است و قرمز نمی‌شود، مگر با --strict یا آزمونی که شناسهٔ ناموجود را نام می‌برد."""

    def report(tested: set[str]) -> None:
        defined, due = frozenset({"INV-A-01", "INV-A-02", "INV-A-03"}), frozenset({"INV-A-01", "INV-A-02"})
        found = SimpleNamespace(defined=defined, due=due, tested=frozenset(tested), missing=defined - tested)
        monkeypatch.setattr(lint, "load_tool", lambda _: SimpleNamespace(scan=lambda _: found))

    report({"INV-A-01"})
    result = hk("lint", "invariants")
    assert result.exit_code == 0
    assert "phase 1: 1 without a test: INV-A-02" in result.output
    assert "later phases: 1 not covered yet" in result.output
    assert hk("lint", "invariants", "--strict").exit_code == 1
    report({"INV-A-01", "INV-A-02"})
    assert hk("lint", "invariants", "--strict").exit_code == 0
    report({"INV-Z-99"})
    result = hk("lint", "invariants")
    assert result.exit_code == 1
    assert "no design section defines: INV-Z-99" in result.output


def test_migration_problems_fail_and_sql_is_written(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    real = migration_lint.load_revisions

    def with_drop(plane: Any) -> Any:
        revisions, _ = real(plane)
        base = revisions[0]
        later = replace(
            base,
            revision="209901010000",
            down_revision=base.revision,
            filename="209901010000_core_drop.py",
            meta=replace(base.meta, module="core"),  # type: ignore[type-var]
            sql="DROP TABLE core.job;",
        )
        return [base, later], ("209901010000",)

    monkeypatch.setattr(migration_lint, "load_revisions", with_drop)
    result = hk("migrations", "lint", "--sql-dir", str(tmp_path / "sql"))
    assert result.exit_code == 1
    assert "data/209901010000_core_drop.py: expand migration drops: DROP TABLE core.job" in result.output
    written = {p.name: p.read_text(encoding="utf-8") for p in (tmp_path / "sql").iterdir()}
    assert written["data_209901010000_core_drop.sql"] == "DROP TABLE core.job;"
    assert set(written) == {"data_209901010000_core_drop.sql", "control_209901010000_core_drop.sql"}


def test_repository_tools_need_a_checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(_source, "repo_root", lambda: tmp_path)
    result = hk("codegen", "all")
    assert result.exit_code == EXIT_CONFIG
    assert "runs from a source checkout" in result.output
