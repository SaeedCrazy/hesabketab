"""`hk lint modules|arch|errors|gucs|invariants` (job `arch-py`)."""

from __future__ import annotations

import importlib
import json
from collections.abc import Iterable, Iterator
from typing import Annotated

import typer

from hesabketab.cli._base import EXIT_CONFIG, err, fail, group
from hesabketab.cli._source import load_tool, repo_root
from hesabketab.kernel.modules import ModuleSpec, Plane

__all__ = ["register"]


def _event_types(module: str) -> frozenset[str]:
    """نوع رویدادهایی که `contracts.events.<module>` اسکیمایشان را دارد."""
    from hesabketab.contracts.events import DomainEvent

    try:
        schemas = importlib.import_module(f"hesabketab.contracts.events.{module}")
    except ModuleNotFoundError:
        return frozenset()
    classes = (v for v in vars(schemas).values() if isinstance(v, type) and issubclass(v, DomainEvent))
    return frozenset(c.EVENT_TYPE for c in classes if c is not DomainEvent)


def _module_problems(specs: Iterable[ModuleSpec]) -> Iterator[str]:
    from hesabketab.registry import resolve_ref

    for spec in specs:
        for ref in spec.refs():
            try:
                resolve_ref(ref)
            except (ImportError, AttributeError) as exc:
                yield f"{spec.name}: {ref} does not resolve ({exc})"
        for event in sorted(spec.publishes - _event_types(spec.name)):
            yield f"{spec.name}: event {event} has no schema in contracts.events.{spec.name}"


def lint_modules() -> None:
    """Validate every ModuleSpec: DAG, namespaces, dotted paths and published event schemas."""
    from hesabketab.kernel.modules import ModuleSpecError
    from hesabketab.registry import load_specs

    try:
        specs = load_specs()
    except ModuleSpecError as exc:
        fail(f"module spec violation: {exc}")
    if problems := list(_module_problems(specs)):
        fail("\n".join(problems))
    for spec in sorted(specs, key=lambda s: (s.plane != Plane.DATA, s.layer, s.name)):
        typer.echo(f"{spec.plane:<7} L{spec.layer} {spec.name:<14} -> {', '.join(sorted(spec.depends_on)) or '-'}")


def lint_arch() -> None:
    """ModuleSpec DAG + generated .importlinter is current + lint-imports (INV-ARCH-07)."""
    lint_modules()
    if stale := load_tool("tools/codegen/codegen.py").run("importlinter", check=True):
        fail(f"{stale[0]} is stale: run `hk codegen importlinter`")
    try:
        configuration = importlib.import_module("importlinter.configuration")
        use_cases = importlib.import_module("importlinter.application.use_cases")
    except ModuleNotFoundError:
        fail("import-linter is not installed (dev dependency group)", EXIT_CONFIG)
    configuration.configure()
    if not use_cases.lint_imports(config_filename=str(repo_root() / "backend" / ".importlinter")):
        raise typer.Exit(1)


def lint_errors() -> None:
    """Error catalogue rules R-ERR, append-only against the released codes, and generated files are current."""
    from hesabketab.kernel.http import error_catalog as catalog

    try:
        defs = catalog.load_defs(repo_root() / "backend" / "src" / "hesabketab")
    except catalog.ErrorCatalogError as exc:
        fail(str(exc))
    released = json.loads((repo_root() / "tools" / "codegen" / "errors_released.json").read_text(encoding="utf-8"))
    problems = [*catalog.lint(defs), *catalog.released_violations(defs, released)]
    if problems:
        fail("\n".join(problems))
    if stale := load_tool("tools/codegen/codegen.py").run("errors", check=True):
        fail("\n".join([*(f"{path} is stale" for path in stale), "run `hk codegen errors`"]))
    typer.echo(f"{len(defs)} error codes, {len(released)} released")


def lint_gucs() -> None:
    """Every place that sets a GUC, in Python, the design SQL and the migrations, against the R-GUC registry."""
    from hesabketab.kernel.db.guc_lint import declared_gucs, python_problems, sql_problems
    from hesabketab.kernel.db.migration_lint import load_revisions
    from hesabketab.kernel.db.sqlfiles import design_sql_dir
    from hesabketab.registry import load_specs

    gucs = declared_gucs(load_specs())
    package = repo_root() / "backend" / "src" / "hesabketab"
    problems: list[str] = []
    files = sorted(package.rglob("*.py"))
    for path in files:
        problems += python_problems(package, path, path.read_text(encoding="utf-8"), gucs)
    scripts = sorted(design_sql_dir().glob("*.sql"))
    for path in scripts:
        problems += sql_problems(path.name, path.read_text(encoding="utf-8"), gucs)
    # revision پایه همان فایل‌های بالاست
    later = [r for plane in Plane for r in load_revisions(plane)[0] if r.down_revision is not None]
    for revision in later:
        problems += sql_problems(revision.filename, revision.sql, gucs)
    if problems:
        fail("\n".join(problems))
    typer.echo(f"{len(gucs)} GUCs; {len(files)} Python, {len(scripts)} SQL file(s), {len(later)} later revision(s)")


def lint_invariants(
    strict: Annotated[bool, typer.Option("--strict", help="exit 1 when a Phase 1 invariant has no test")] = False,
) -> None:
    """Report invariants of docs/design that no application-level test names (01 §9, plan 1.11)."""
    report = load_tool("tools/codegen/invariants.py").scan(repo_root())
    typer.echo(f"{len(report.defined)} invariants defined, {len(report.tested)} named by tests")
    if unknown := sorted(report.tested - report.defined):
        fail(f"tests name invariants that no design section defines: {', '.join(unknown)}")
    typer.echo(f"later phases: {len(report.missing - report.due)} not covered yet")
    if missing := sorted(report.missing & report.due):
        err(f"phase 1: {len(missing)} without a test: {', '.join(missing)}")
        if strict:
            raise typer.Exit(1)


def register(app: typer.Typer) -> None:
    lint = group(app, "lint")
    lint.command("modules")(lint_modules)
    lint.command("arch")(lint_arch)
    lint.command("errors")(lint_errors)
    lint.command("gucs")(lint_gucs)
    lint.command("invariants")(lint_invariants)
