"""فرمان `hk` (۰۱ §۵-۲۵، §۵-۵-ب).

فاز ۰: `serve`، `migrate`، `openapi export`، `lint arch`، `lint modules` و `config check` کار می‌کنند. فرمان‌های دیگر
طراحی (`worker`، `scheduler`، `backfill`، `verify`، `tenant`، `migrations lint`، `lint errors|routes|events`) عمداً با
پیام «در فاز ۰ پیاده نشده» و کد خروج 69 (EX_UNAVAILABLE) تمام می‌شوند تا هیچ اسکریپتی بی‌صدا از آن‌ها رد نشود.

کدهای خروج: 0 موفق؛ 1 نقض lint یا ناهمخوانی؛ 2 پیکربندی یا آرگومان نامعتبر؛ 69 پیاده‌نشده در این فاز.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from tomllib import TOMLDecodeError
from types import ModuleType
from typing import Annotated, Any, NoReturn

import typer
from pydantic import ValidationError
from pydantic_settings import SettingsError

from hesabketab.kernel.modules import Plane, Role

__all__ = ["app", "main"]

EXIT_LINT = 1
EXIT_CONFIG = 2
EXIT_NOT_IMPLEMENTED = 69

# pretty_exceptions_show_locals: متغیر محلی traceback می‌تواند DSN با رمز باشد؛ صریح خاموش است، نه با پیش‌فرض typer
app = typer.Typer(
    name="hk",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_show_locals=False,
    help="Hesabketab backend command line.",
)
lint_app = typer.Typer(no_args_is_help=True, help="Static checks (CI job arch-py).")
openapi_app = typer.Typer(no_args_is_help=True, help="OpenAPI contract.")
config_app = typer.Typer(no_args_is_help=True, help="Configuration.")
migrations_app = typer.Typer(no_args_is_help=True, help="Migration tooling.")
app.add_typer(lint_app, name="lint")
app.add_typer(openapi_app, name="openapi")
app.add_typer(config_app, name="config")
app.add_typer(migrations_app, name="migrations")

_SERVE_ROLES = frozenset({Role.API, Role.EDGE, Role.ASSISTANT, Role.PLATFORM_API})


def _err(message: str) -> None:
    typer.echo(message, err=True)


def _not_implemented(command: str, phase: str) -> NoReturn:
    _err(f"hk {command}: not implemented in phase 0 (built in roadmap {phase}; docs/design/11-roadmap.md)")
    raise typer.Exit(EXIT_NOT_IMPLEMENTED)


def _settings(**overrides: Any) -> Any:
    from hesabketab.kernel.settings import Settings

    try:
        return Settings(**overrides)
    except ValidationError as exc:
        # فقط مسیر فیلد، پیام و نوع خطا؛ مقدار ورودی ممکن است خود راز باشد
        problems = exc.errors(include_input=False, include_url=False, include_context=False)
        lines = [f"  {'.'.join(str(p) for p in e['loc']) or 'settings'}: {e['msg']} [{e['type']}]" for e in problems]
        _err("\n".join(["invalid configuration:", *lines]))
        raise typer.Exit(EXIT_CONFIG) from None
    except (SettingsError, TOMLDecodeError) as exc:  # HK_DB که JSON نیست، یا فایل TOML خراب؛ متن خطا مقدار ندارد
        _err(f"invalid configuration: {exc}")
        raise typer.Exit(EXIT_CONFIG) from None


@app.command()
def serve(
    role: Annotated[Role, typer.Option(help="process role (D-08)")] = Role.API,
    plane: Annotated[Plane, typer.Option(help="data or control plane")] = Plane.DATA,
    host: Annotated[str, typer.Option()] = "0.0.0.0",  # noqa: S104  # داخل کانتینر؛ Caddy جلوی آن است
    port: Annotated[int, typer.Option()] = 8000,
    workers: Annotated[int, typer.Option(min=1, max=8)] = 1,
) -> None:
    """Run the ASGI server (uvicorn) for an HTTP role."""
    if role not in _SERVE_ROLES:
        _err(f"hk serve does not run role {role}; use `hk worker` or `hk scheduler` (phase 1)")
        raise typer.Exit(EXIT_CONFIG)
    settings = _settings(plane=plane, role=role)  # شروع نکردن با پیکربندی نامعتبر (D-18)
    os.environ["HK_PLANE"] = plane.value
    os.environ["HK_ROLE"] = role.value
    import uvicorn

    from hesabketab.kernel.observability.logging import configure_logging

    configure_logging(settings.log_level, settings.log_format)
    loop = "uvloop" if importlib.util.find_spec("uvloop") else "asyncio"
    http = "httptools" if importlib.util.find_spec("httptools") else "h11"
    uvicorn.run(
        "hesabketab.app:create_app_from_env",
        factory=True,
        host=host,
        port=port,
        workers=workers,
        loop=loop,
        http=http,
        proxy_headers=True,
        server_header=False,
        # لاگ uvicorn (از جمله نشانی کامل با query در access log) از handler ریشه با RedactingFormatter می‌گذرد
        log_config=None,
    )


@app.command()
def migrate(
    plane: Annotated[Plane, typer.Option(help="data (version table core.alembic_version) or control")] = Plane.DATA,
    revision: Annotated[str, typer.Option(help="target revision")] = "head",
    sql: Annotated[bool, typer.Option("--sql", help="print SQL instead of executing (offline)")] = False,
) -> None:
    """Upgrade the schema (direct connection, never PgBouncer). There is no downgrade (D-14)."""
    from alembic import command

    from hesabketab.kernel.db.engine import migrate_engine
    from hesabketab.kernel.db.migrate import alembic_config, current_revision, upgrade

    if sql:
        command.upgrade(alembic_config(plane), revision, sql=True)
        return
    from hesabketab.kernel.settings import SecretResolutionError

    settings = _settings(plane=plane, role=Role.MIGRATE)
    try:
        dsn = settings.migrate_dsn()
    except (ValueError, SecretResolutionError) as exc:
        _err(f"invalid migrate connection: {exc}")
        raise typer.Exit(EXIT_CONFIG) from None
    upgrade(plane, dsn, deployment=settings.deployment, cell_id=settings.cell_id, revision=revision)
    engine = migrate_engine(dsn)
    try:
        with engine.connect() as conn:
            typer.echo(f"{plane} plane at revision {current_revision(conn, plane)}")
    finally:
        engine.dispose()


def _openapi_document(plane: Plane) -> str:
    from hesabketab.app import create_app

    role = Role.API if plane is Plane.DATA else Role.PLATFORM_API
    document = create_app(plane, role).openapi()
    return json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


@openapi_app.command("export")
def openapi_export(
    plane: Annotated[Plane, typer.Option()] = Plane.DATA,
    output: Annotated[Path | None, typer.Option(help="write to this file instead of stdout")] = None,
    check: Annotated[Path | None, typer.Option(help="fail if this committed file differs")] = None,
) -> None:
    """Export the OpenAPI 3.1 document (CI job openapi)."""
    document = _openapi_document(plane)
    if check is not None:
        if not check.is_file() or check.read_text(encoding="utf-8") != document:
            _err(f"{check} is stale: run `hk openapi export --plane {plane} --output {check}`")
            raise typer.Exit(EXIT_LINT)
        return
    if output is not None:
        output.write_text(document, encoding="utf-8")
    else:
        sys.stdout.write(document)


def _load_generator() -> ModuleType:
    from hesabketab.kernel.db.sqlfiles import backend_root

    path = backend_root().parent / "tools" / "arch" / "gen_importlinter.py"
    spec = importlib.util.spec_from_file_location("gen_importlinter", path)
    if spec is None or spec.loader is None or not path.is_file():
        _err(f"{path} not found: `hk lint arch` runs from a source checkout")
        raise typer.Exit(EXIT_CONFIG)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@lint_app.command("modules")
def lint_modules() -> None:
    """Validate the ModuleSpec DAG (layers, same-layer edges, planes)."""
    from hesabketab.kernel.modules import ModuleSpecError
    from hesabketab.registry import load_specs

    try:
        specs = load_specs()
    except ModuleSpecError as exc:
        _err(f"module DAG violation: {exc}")
        raise typer.Exit(EXIT_LINT) from None
    for spec in sorted(specs, key=lambda s: (s.plane != Plane.DATA, s.layer, s.name)):
        typer.echo(f"{spec.plane:<7} L{spec.layer} {spec.name:<14} -> {', '.join(sorted(spec.depends_on)) or '-'}")


@lint_app.command("arch")
def lint_arch() -> None:
    """ModuleSpec DAG + generated .importlinter is current + lint-imports (INV-ARCH-07)."""
    from hesabketab.kernel.db.sqlfiles import backend_root

    lint_modules()
    generator = _load_generator()
    config = backend_root() / ".importlinter"
    if not config.is_file() or config.read_text(encoding="utf-8") != generator.render():
        _err(f"{config} is stale: run `uv run python ../tools/arch/gen_importlinter.py --write`")
        raise typer.Exit(EXIT_LINT)
    try:
        configuration = importlib.import_module("importlinter.configuration")
        use_cases = importlib.import_module("importlinter.application.use_cases")
    except ModuleNotFoundError:
        _err("import-linter is not installed (dev dependency group)")
        raise typer.Exit(EXIT_CONFIG) from None
    configuration.configure()
    if not use_cases.lint_imports(config_filename=str(config)):
        raise typer.Exit(EXIT_LINT)


@lint_app.command("errors")
def lint_errors() -> None:
    """Error catalog lint (R-ERR) — phase 1."""
    _not_implemented("lint errors", "phase 1")


@lint_app.command("routes")
def lint_routes() -> None:
    """Route permission lint (INV-ARCH-13) — phase 1."""
    _not_implemented("lint routes", "phase 1")


@lint_app.command("events")
def lint_events() -> None:
    """Event subscription parity lint — phase 1."""
    _not_implemented("lint events", "phase 1")


@migrations_app.command("lint")
def migrations_lint() -> None:
    """Migration phase/online-safety lint (INV-OPS-06) — phase 1."""
    _not_implemented("migrations lint", "phase 1")


@config_app.command("check")
def config_check() -> None:
    """Load and validate configuration from defaults, TOML and HK_* (secret references only, never values)."""
    settings = _settings()
    typer.echo(json.dumps(settings.model_dump(mode="json"), ensure_ascii=False, indent=2, sort_keys=True))


@app.command()
def worker() -> None:
    """Job worker (D-07) — phase 1."""
    _not_implemented("worker", "phase 1")


@app.command()
def scheduler() -> None:
    """Leaderless scheduler (D-07) — phase 1."""
    _not_implemented("scheduler", "phase 1")


@app.command()
def backfill() -> None:
    """Batched backfill framework (۵-۱۴-۱) — phase 1."""
    _not_implemented("backfill", "phase 1")


@app.command()
def verify() -> None:
    """hk verify roles|integrity — phase 1."""
    _not_implemented("verify", "phase 1")


@app.command()
def tenant() -> None:
    """Tenant provisioning from the CLI (minimal control plane) — phase 1."""
    _not_implemented("tenant", "phase 1")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
